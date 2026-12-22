"""Standalone guard: the node imports only the standard library and itself, and every import is at top level (except
the two functions of providers.py that start a run, where a top import would be a cycle through store.py)."""
import ast
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
LAZY = {('providers.py', 'own_run'), ('providers.py', 'delegated_run')}
SOURCES = [ROOT / 'peernode.py', *sorted((ROOT / 'peernode').glob('*.py'))]


def imported(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node, alias.name.split('.')[0], 0
        elif isinstance(node, ast.ImportFrom):
            yield node, (node.module or '').split('.')[0], node.level


class StandaloneTests(unittest.TestCase):
    def test_only_stdlib_and_the_package_are_imported(self):
        allowed = set(sys.stdlib_module_names) | {'peernode'}
        for path in SOURCES:
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node, name, level in imported(tree):
                with self.subTest(file=path.name, module=name):
                    self.assertTrue(level > 0 or name in allowed, '%s imports %s' % (path.name, name))

    def test_no_import_inside_a_function(self):
        for path in SOURCES:
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for function in (node for node in ast.walk(tree)
                             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
                             and (path.name, getattr(node, 'name', 'lambda')) not in LAZY):
                for node in ast.walk(function):
                    with self.subTest(file=path.name, function=getattr(function, 'name', 'lambda')):
                        self.assertNotIsInstance(node, (ast.Import, ast.ImportFrom))

    def test_files_stay_under_500_lines(self):
        for path in SOURCES:
            with self.subTest(file=path.name):
                self.assertLessEqual(len(path.read_text(encoding='utf-8').splitlines()), 500)


if __name__ == '__main__':
    unittest.main()
