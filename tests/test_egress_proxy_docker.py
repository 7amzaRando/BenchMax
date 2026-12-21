"""Real-Docker pin for the filtered egress proxy (BigCodeBench path).

Runs in CI's Linux docker job (and locally when Docker is up). Proves the
only route out of the benchmark container is the proxy, and that the proxy
refuses private/LAN/metadata targets while allowing the public internet.
"""
import json
import subprocess

import pytest

from backend.sandbox.docker_executor import IMAGE_NAME, egress_sidecar, is_docker_available

PROBE = r"""
import json, socket, urllib.request, urllib.error
out = {}

def get(url):
    try:
        with urllib.request.urlopen(url, timeout=20) as r:
            return {"status": r.status}
    except urllib.error.HTTPError as e:
        return {"http_error": e.code}
    except Exception as e:
        return {"error": type(e).__name__}

out["proxy_public"] = get("http://example.com/")
out["proxy_private"] = get("http://192.168.1.1/")
out["proxy_metadata"] = get("http://169.254.169.254/latest/meta-data/")

def raw(host, port):
    try:
        s = socket.create_connection((host, port), timeout=5)
        s.close()
        return "connected"
    except Exception as e:
        return "blocked:" + type(e).__name__

out["raw_public"] = raw("1.1.1.1", 53)
print(json.dumps(out))
"""


@pytest.mark.docker
def test_egress_proxy_blocks_private_and_allows_public():
    if not is_docker_available():
        pytest.skip("Docker daemon not running")
    proxy_env = ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy")
    with egress_sidecar("test_egress", image=IMAGE_NAME,
                        sidecar_args=["http-proxy", "--port", "8888"]) as side:
        proxy = f"http://{side.name}:8888"
        cmd = ["docker", "run", "--rm", "--network", side.network]
        for key in proxy_env:
            cmd += ["-e", f"{key}={proxy}"]
        cmd += ["-e", "NO_PROXY=", IMAGE_NAME, "python", "-c", PROBE]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)

    assert r.returncode == 0, r.stderr[-1000:]
    out = json.loads(r.stdout.strip().splitlines()[-1])
    assert out["proxy_public"].get("status") == 200, out
    assert out["proxy_private"].get("http_error") == 403, out
    assert out["proxy_metadata"].get("http_error") == 403, out
    # Without the proxy env there is no route at all off the internal network.
    assert out["raw_public"].startswith("blocked:"), out
