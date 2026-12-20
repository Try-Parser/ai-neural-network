"""The listener service `share` starts and `share off` removes, and the firewall step it prints (never runs).

Windows: the `Peer Node Serve` logon task of the current user. Linux: a systemd user unit. macOS: a launchd agent.
Every command goes through one runner, so tests can prove that no firewall command is ever executed.
"""
import ipaddress
import os
from pathlib import Path
import subprocess
import sys

from .crypto import PeerError

TASK = 'Peer Node Serve'
UNIT = 'peer-node-serve.service'
AGENT = 'peer-node.serve'
LAUNCHD_FLAG = 'PEER_NODE_LAUNCHD'
EXIT_KEY_MACHINE = 78


def run_command(argv):
    try:
        return subprocess.run(argv, capture_output=True, timeout=60).returncode
    except (OSError, subprocess.TimeoutExpired):
        return -1


def allow_ranges(text):
    """The --allow list as strict networks; any invalid range refuses before anything changes."""
    if not text:
        return []
    ranges = []
    for part in text.split(','):
        try:
            ranges.append(str(ipaddress.ip_network(part.strip(), strict=True)))
        except ValueError:
            raise PeerError('An allowed range is not an address or range, for example 198.51.100.0/24 '
                            '(nothing was changed).') from None
    return ranges


def ps_quote(text):
    return "'" + str(text).replace("'", "''") + "'"


class Service:
    def __init__(self, app, python=None, home=None, platform=sys.platform, run=None, uid=None):
        self.app, self.python, self.platform = Path(app), Path(python or sys.executable), platform
        self.run = run or run_command
        self.home = Path(home) if home else Path.home()
        self.uid = uid if uid is not None else (os.getuid() if hasattr(os, 'getuid') else 0)

    @property
    def script(self):
        return self.app / 'peernode.py'

    def pythonw(self):
        candidate = self.python.with_name('pythonw.exe')
        return candidate if candidate.is_file() else self.python

    # Windows --------------------------------------------------------------------------------------------------
    def task_script(self):
        return ('$action = New-ScheduledTaskAction -Execute %s -Argument %s; '
                '$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; '
                '$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited; '
                'Register-ScheduledTask -TaskName %s -Action $action -Trigger $trigger -Principal $principal -Force; '
                'Start-ScheduledTask -TaskName %s' % (ps_quote(self.pythonw()), ps_quote('-I -B "%s" serve' % self.script),
                                                      ps_quote(TASK), ps_quote(TASK)))

    def powershell(self, script):
        return ['powershell', '-NoProfile', '-NonInteractive', '-Command', script]

    # Linux ----------------------------------------------------------------------------------------------------
    @property
    def unit_path(self):
        return self.home / '.config' / 'systemd' / 'user' / UNIT

    def unit_text(self):
        return ('[Unit]\nDescription=Peer node listener\nAfter=network-online.target\n\n'
                '[Service]\nExecStart="%s" -I -B "%s" serve\nRestart=on-failure\nRestartSec=10\nRestartPreventExitStatus=%d\n\n'
                '[Install]\nWantedBy=default.target\n' % (self.python, self.script, EXIT_KEY_MACHINE))

    # macOS ----------------------------------------------------------------------------------------------------
    @property
    def plist_path(self):
        return self.home / 'Library' / 'LaunchAgents' / (AGENT + '.plist')

    def plist_text(self):
        arguments = ''.join('    <string>%s</string>\n' % xml(part) for part in
                            (self.python, '-I', '-B', self.script, 'serve'))
        return ('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                '<plist version="1.0">\n<dict>\n  <key>Label</key>\n  <string>%s</string>\n'
                '  <key>ProgramArguments</key>\n  <array>\n%s  </array>\n'
                '  <key>EnvironmentVariables</key>\n  <dict>\n    <key>%s</key>\n    <string>1</string>\n  </dict>\n'
                '  <key>RunAtLoad</key>\n  <true/>\n'
                '  <key>KeepAlive</key>\n  <dict>\n    <key>SuccessfulExit</key>\n    <false/>\n  </dict>\n'
                '</dict>\n</plist>\n' % (AGENT, arguments, LAUNCHD_FLAG))

    # Common ---------------------------------------------------------------------------------------------------
    def kind(self):
        if self.platform == 'win32':
            return 'windows'
        return 'macos' if self.platform == 'darwin' else 'linux'

    def install(self):
        """Register and start the listener; returns a list of lines to print (a failed start is reported)."""
        kind = self.kind()
        if kind == 'windows':
            ok = self.run(self.powershell(self.task_script())) == 0
            return [] if ok else ['The logon task could not be registered; start serve yourself.']
        if kind == 'linux':
            write_file(self.unit_path, self.unit_text())
            ok = self.run(['systemctl', '--user', 'daemon-reload']) == 0 and \
                self.run(['systemctl', '--user', 'enable', '--now', UNIT]) == 0
            lines = ['Wrote %s.' % self.unit_path,
                     'To keep it running without a login session: loginctl enable-linger %s' % user_name()]
            return lines + ([] if ok else ['systemctl --user did not start it (no user systemd here?); '
                                           'start serve yourself.'])
        write_file(self.plist_path, self.plist_text())
        ok = self.run(['launchctl', 'bootstrap', 'gui/%d' % self.uid, str(self.plist_path)]) == 0
        return ['Wrote %s.' % self.plist_path] + ([] if ok else ['launchctl did not load it; start serve yourself.'])

    def remove(self):
        kind = self.kind()
        if kind == 'windows':
            self.run(self.powershell('Unregister-ScheduledTask -TaskName %s -Confirm:$false' % ps_quote(TASK)))
        elif kind == 'linux':
            self.run(['systemctl', '--user', 'disable', '--now', UNIT])
            self.unit_path.unlink(missing_ok=True)
        else:
            self.run(['launchctl', 'bootout', 'gui/%d/%s' % (self.uid, AGENT)])
            self.plist_path.unlink(missing_ok=True)

    def running(self):
        kind = self.kind()
        if kind == 'windows':
            return self.run(self.powershell("if ((Get-ScheduledTask -TaskName %s -ErrorAction SilentlyContinue).State "
                                            "-ne 'Running') { exit 1 }" % ps_quote(TASK))) == 0
        if kind == 'linux':
            return self.unit_path.is_file() and self.run(['systemctl', '--user', 'is-active', '--quiet', UNIT]) == 0
        return self.plist_path.is_file() and self.run(['launchctl', 'print', 'gui/%d/%s' % (self.uid, AGENT)]) == 0

    def stop(self):
        kind = self.kind()
        if kind == 'windows':
            self.run(self.powershell('Stop-ScheduledTask -TaskName %s' % ps_quote(TASK)))
        elif kind == 'linux':
            self.run(['systemctl', '--user', 'stop', UNIT])
        else:
            self.run(['launchctl', 'bootout', 'gui/%d/%s' % (self.uid, AGENT)])

    def start(self):
        kind = self.kind()
        if kind == 'windows':
            self.run(self.powershell('Start-ScheduledTask -TaskName %s' % ps_quote(TASK)))
        elif kind == 'linux':
            self.run(['systemctl', '--user', 'start', UNIT])
        else:
            self.run(['launchctl', 'bootstrap', 'gui/%d' % self.uid, str(self.plist_path)])

    def firewall_step(self, mode, host, port, ranges):
        """The firewall step for the owner to run; the node never runs it."""
        kind = self.kind()
        if kind == 'windows':
            remote = ','.join(ranges) if ranges else ('LocalSubnet' if mode == 'local' else 'Any')
            return ['In an administrator PowerShell, allow the one listen port (if Windows shows its own prompt, '
                    'press Cancel and use this):',
                    '  $index = (Get-NetIPAddress -IPAddress %s).InterfaceIndex; '
                    '$category = (Get-NetConnectionProfile -InterfaceIndex $index).NetworkCategory -replace '
                    "'Authenticated',''; New-NetFirewallRule -DisplayName %s -Direction Inbound -Action Allow "
                    '-Program %s -Protocol TCP -LocalPort %d -RemoteAddress %s -Profile $category'
                    % (ps_quote(host), ps_quote(TASK), ps_quote(self.pythonw()), port, remote)]
        source = ', '.join(ranges) if ranges else ('this LAN only' if mode == 'local' else 'any address')
        if kind == 'linux':
            return ['Firewall (yours to set, in the host firewall or the cloud provider\'s): allow TCP port %d '
                    'from %s.' % (port, source)]
        return ['macOS asks on the first listen; allow it. Ranges for a network firewall: TCP %d from %s.'
                % (port, source)]


def xml(value):
    return str(value).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')


def write_file(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(text, encoding='utf-8')
    os.replace(temporary, path)


def user_name():
    try:
        return os.getlogin()
    except OSError:
        return os.environ.get('USER') or os.environ.get('USERNAME') or '<user>'
