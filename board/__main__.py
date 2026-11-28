import uvicorn

from board.core import config


def main() -> None:
    uvicorn.run("board.main:create_app", factory=True, host=config.HOST, port=config.PORT)


if __name__ == "__main__":
    main()
