"""Keep existing stdio client configurations working."""

from scrawler_mcp.mcp_server import server

if __name__ == "__main__":
    server.run(transport="stdio")
