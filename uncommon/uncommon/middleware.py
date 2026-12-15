from urllib.parse import urlsplit

from django.conf import settings
from django.http import HttpResponsePermanentRedirect


class CanonicalHostMiddleware:
    """Redirect the production storefront to HTTPS on its canonical host."""

    def __init__(self, get_response):
        self.get_response = get_response
        self.canonical_host = urlsplit(settings.SITE_URL).netloc.lower()
        self.www_host = f"www.{self.canonical_host}"

    def __call__(self, request):
        normalized_path = f"{request.path_info.rstrip('/')}/"
        exempt_paths = {
            "/healthz/",
            "/payment/webhook/",
            "/delivery/webhook/tracking/",
            "/payment/verify/",
        }
        if normalized_path in exempt_paths or request.method not in {"GET", "HEAD"}:
            return self.get_response(request)

        request_host = request.get_host().split(":", 1)[0].lower()
        if request_host in {self.canonical_host, self.www_host} and (
            request_host != self.canonical_host or not request.is_secure()
        ):
            return HttpResponsePermanentRedirect(
                f"{settings.SITE_URL.rstrip('/')}{request.get_full_path()}"
            )
        return self.get_response(request)
