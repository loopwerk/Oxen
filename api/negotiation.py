from rest_framework.negotiation import BaseContentNegotiation


class IgnoreAcceptHeader(BaseContentNegotiation):
    """
    For an endpoint with only one kind of response, such as the invoice PDF: what the client accepts doesn't
    matter. An error is rendered by the first renderer, JSON.
    """

    def select_parser(self, request, parsers):
        return parsers[0]

    def select_renderer(self, request, renderers, format_suffix=None):
        return renderers[0], renderers[0].media_type
