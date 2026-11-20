import json
import subprocess
import pytest
from backend.sandbox.safe_executor import check_correctness_livecodebench


_docker_probe_cache: dict = {}


def _docker_image_available() -> bool:
    """Check if the benchmax-sandbox Docker image exists locally.

    Result cached per session — the subprocess probe runs at most once,
    at test-setup time (never at collection or import).
    """
    if "available" in _docker_probe_cache:
        return _docker_probe_cache["available"]
    try:
        r = subprocess.run(
            ["docker", "image", "inspect", "benchmax-sandbox:latest"],
            capture_output=True, timeout=10,
        )
        _docker_probe_cache["available"] = (r.returncode == 0)
    except Exception:
        _docker_probe_cache["available"] = False
    return _docker_probe_cache["available"]


needs_docker = pytest.mark.docker


@pytest.fixture(autouse=True)
def _skip_without_docker(request):
    """Skip docker-marked tests at setup time if the image isn't built."""
    if request.node.get_closest_marker("docker") is not None:
        if not _docker_image_available():
            pytest.skip("benchmax-sandbox Docker image not built")


@needs_docker
class TestLCBInputParsing:
    """Bug 1: input strings contain literal \n that need unescaping before splitting."""

    def test_two_sum_class(self):
        code = '''
class Solution:
    def twoSum(self, nums, target):
        for i in range(len(nums)):
            for j in range(i+1, len(nums)):
                if nums[i] + nums[j] == target:
                    return [i, j]
        return []
'''
        io = {
            'inputs': ['[2,7,11,15]\\n9', '[3,2,4]\\n6', '[3,3]\\n6'],
            'outputs': ['[0, 1]', '[1, 2]', '[0, 1]'],
            'fn_name': 'twoSum'
        }
        result = check_correctness_livecodebench(code, json.dumps(io), timeout=10.0)
        assert result["passed"], f"Expected pass but got: {result}"

    def test_two_sum_function(self):
        code = '''
def twoSum(nums, target):
    for i in range(len(nums)):
        for j in range(i+1, len(nums)):
            if nums[i] + nums[j] == target:
                return [i, j]
    return []
'''
        io = {
            'inputs': ['[2,7,11,15]\\n9'],
            'outputs': ['[0, 1]'],
            'fn_name': 'twoSum'
        }
        result = check_correctness_livecodebench(code, json.dumps(io), timeout=10.0)
        assert result["passed"], f"Expected pass but got: {result}"

    def test_single_arg_function(self):
        code = '''
def factorial(n):
    if n <= 1:
        return 1
    return n * factorial(n - 1)
'''
        io = {
            'inputs': ['5', '0', '1'],
            'outputs': ['120', '1', '1'],
            'fn_name': 'factorial'
        }
        result = check_correctness_livecodebench(code, json.dumps(io), timeout=10.0)
        assert result["passed"], f"Expected pass but got: {result}"


@needs_docker
class TestLCBImportStar:
    """Bug 2: _safe_lcb_import crashes on 'from module import *' with 'No module named string.*'."""

    def test_from_string_import_star(self):
        code = '''
from string import *

def is_palindrome(s):
    cleaned = ''.join(c.lower() for c in s if c.isalnum())
    return cleaned == cleaned[::-1]
'''
        io = {
            'inputs': ['"racecar"'],
            'outputs': ['true'],
            'fn_name': 'is_palindrome'
        }
        result = check_correctness_livecodebench(code, json.dumps(io), timeout=10.0)
        assert result["passed"], f"Expected pass but got: {result}"

    def test_from_collections_import_star(self):
        code = '''
from collections import *

def count_chars(s):
    return dict(Counter(s))
'''
        io = {
            'inputs': ['"hello"'],
            'outputs': ['{"h": 1, "e": 1, "l": 2, "o": 1}'],
            'fn_name': 'count_chars'
        }
        result = check_correctness_livecodebench(code, json.dumps(io), timeout=10.0)
        assert result["passed"], f"Expected pass but got: {result}"


@needs_docker
class TestLCBNegative:
    """Negative cases: wrong code must FAIL with a non-empty error message."""

    def test_wrong_two_sum_fails(self):
        code = '''
def twoSum(nums, target):
    return []
'''
        io = {
            'inputs': ['[2,7,11,15]\\n9'],
            'outputs': ['[0, 1]'],
            'fn_name': 'twoSum'
        }
        result = check_correctness_livecodebench(code, json.dumps(io), timeout=10.0)
        assert result["passed"] is False, f"Wrong answer must fail but got: {result}"
        assert isinstance(result["result"], str) and result["result"].strip(), result

    def test_wrong_factorial_fails(self):
        code = '''
def factorial(n):
    return 0
'''
        io = {
            'inputs': ['5'],
            'outputs': ['120'],
            'fn_name': 'factorial'
        }
        result = check_correctness_livecodebench(code, json.dumps(io), timeout=10.0)
        assert result["passed"] is False, f"Wrong answer must fail but got: {result}"
        assert isinstance(result["result"], str) and result["result"].strip(), result
