import ast
from pathlib import Path


def test_test_functions_are_defined_at_module_level():
    for path in Path(__file__).parent.glob("test_*.py"):
        tree = ast.parse(path.read_text())
        nested_tests = [
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
            and node not in tree.body
        ]
        assert not nested_tests, f"{path} has nested test functions: {nested_tests}"
