"""Cache headers for the API answers that describe a signed-in person.

Back and forward arrows are the browser's memory, not the server's: a restored
page does not ask again, and if the last answer is still in the cache, that
answer is what the person sees -- credentials or not. Every staff screen in
ISMP is served from the API, so a cacheable API answer is a way back into a
signed-out app.

The sign-out path already clears the query cache and re-checks the session, but
that only helps a page that runs. A page restored from the back/forward cache
may paint before any of it runs, which is why the header is set here as well:
it ships with the answer, so no caller has to remember it.

Answers that already carry a ``Cache-Control`` of their own keep it. That is
how the public catalogue stays cacheable for a day and attachments stay
private: both set the header deliberately, and this middleware never argues
with a view.
"""

from django.utils.cache import patch_vary_headers

# Only the API. The frontend's own HTML is a static file with its own headers.
API_PREFIX = "/api/"

# `no-store` forbids writing the response down at all, which is what stops the
# forward arrow restoring a signed-in answer. The rest is for caches that honour
# `Pragma`/`Expires` but not `no-store`.
NO_STORE = "no-store, no-cache, must-revalidate, private, max-age=0"


class NoStoreApiResponses:
    """Mark API answers uncacheable unless the view said otherwise.

    ``Vary: Cookie`` matters as much as ``no-store``: without it a shared cache
    that ignores the directive could still hand one person's answer to another.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        if not (getattr(request, "path_info", "") or "").startswith(API_PREFIX):
            return response
        if response.has_header("Cache-Control"):
            return response

        response["Cache-Control"] = NO_STORE
        response["Pragma"] = "no-cache"
        response["Expires"] = "0"
        patch_vary_headers(response, ("Cookie",))
        return response
