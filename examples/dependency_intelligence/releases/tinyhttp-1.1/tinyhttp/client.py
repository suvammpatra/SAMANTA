class Response:
    def __init__(self, url: str, status: int = 200) -> None:
        self.url = url
        self.status = status


class Session:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def get(self, url, timeout=None) -> Response:
        return Response(url)

    def close(self) -> None:
        pass


def get(url, timeout=None) -> Response:  # 1.1: timeout= added
    return Response(url)
