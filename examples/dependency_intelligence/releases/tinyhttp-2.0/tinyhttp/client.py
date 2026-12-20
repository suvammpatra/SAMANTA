class Response:
    def __init__(self, url: str, status: int = 200) -> None:
        self.url = url
        self.status = status

    def json(self):  # 2.0: Response.json() added
        return {}


class Session:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def get(self, url, timeout=None) -> Response:
        return Response(url)

    def post(self, url, data=None, timeout=None) -> Response:  # 2.0: post() added
        return Response(url, 201)

    def close(self) -> None:
        pass


def get(url, timeout=None) -> Response:
    return Response(url)
