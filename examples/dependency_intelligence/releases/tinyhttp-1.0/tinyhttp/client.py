class Response:
    def __init__(self, url: str, status: int = 200) -> None:
        self.url = url
        self.status = status


class Session:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get(self, url) -> Response:
        return Response(url)


def get(url) -> Response:
    return Response(url)
