import uvicorn

from app import config


def main() -> None:
    uvicorn.run("app.main:create_app", factory=True, host=config.HOST, port=config.PORT)


if __name__ == "__main__":
    main()
