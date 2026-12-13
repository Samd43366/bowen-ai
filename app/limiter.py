from slowapi import Limiter
from slowapi.util import get_remote_address

# Keyed by client IP. Behind a platform proxy, run uvicorn with --proxy-headers so the
# real client address is used.
limiter = Limiter(key_func=get_remote_address)
