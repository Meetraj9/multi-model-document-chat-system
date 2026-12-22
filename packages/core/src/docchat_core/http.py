import httpx

# Many servers, ours included, close a connection after 5 idle seconds, which is also how long httpx
# keeps one. A request sent at that moment is lost, so the client has to let go first.
CONNECTION_LIMITS = httpx.Limits(
    max_connections=100, max_keepalive_connections=20, keepalive_expiry=2
)
