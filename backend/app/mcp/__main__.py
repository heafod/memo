"""入口：在 backend/ 下执行 ``uv run python -m app.mcp``（stdio）。"""

from app.mcp.server import run

if __name__ == "__main__":
    run()
