import os

# Python ignores wildcard entries such as "127.*" in NO_PROXY, so on a machine with
# http_proxy set the loopback test servers would be reached through the proxy.
os.environ["NO_PROXY"] = os.environ["no_proxy"] = "127.0.0.1,localhost,::1"
