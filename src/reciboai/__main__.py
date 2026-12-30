from argparse import ArgumentParser

import uvicorn

from reciboai.infrastructure.logging import LOG_CONFIG


def main() -> None:
    parser = ArgumentParser(description="Inicia ReciboAI con Uvicorn.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run(
        "reciboai.api.app:app",
        host=args.host,
        port=args.port,
        log_config=LOG_CONFIG,
        access_log=False,
    )


if __name__ == "__main__":
    main()
