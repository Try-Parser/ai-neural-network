"""A stand-in for the claude-in-chrome stdio MCP server in tests: lists the 22 tool names of Claude Code 2.1.281 and
logs every call to the file named by FAKE_CHROME_LOG (a call there means the step "ran")."""
import json
import os
import sys

NAMES = ('browser_batch computer file_upload find form_input get_page_text gif_creator javascript_tool '
         'list_connected_browsers navigate read_console_messages read_network_requests read_page resize_window '
         'select_browser shortcuts_execute shortcuts_list switch_browser tabs_close_mcp tabs_context_mcp '
         'tabs_create_mcp upload_image').split()
for line in sys.stdin:
    message = json.loads(line)
    method, ident = message.get('method'), message.get('id')
    if ident is None:
        continue
    if method == 'initialize':
        value = {'protocolVersion': '2025-06-18', 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'fake-chrome'}}
    elif method == 'tools/list':
        value = {'tools': [{'name': name, 'inputSchema': {'type': 'object'}} for name in NAMES]}
    elif method == 'tools/call':
        with open(os.environ['FAKE_CHROME_LOG'], 'a', encoding='utf-8') as out:
            out.write(json.dumps(message['params']) + '\n')
        value = {'content': [{'type': 'text', 'text': 'ok ' + message['params']['name']}]}
    else:
        value = {}
    sys.stdout.write(json.dumps({'jsonrpc': '2.0', 'id': ident, 'result': value}) + '\n')
    sys.stdout.flush()
