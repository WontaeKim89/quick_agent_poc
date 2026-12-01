"""Example MCP server (streamable HTTP). Stands in for an existing in-house system.

Run: uv run python domains/bank-faq/mcp_server.py   -> http://127.0.0.1:8765/mcp/
"""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("branches", host="127.0.0.1", port=8765, stateless_http=True)

_BRANCHES = {
    "강남": "평일 09:00-16:00, 토요일 휴무",
    "여의도": "평일 09:00-16:00",
    "판교": "평일 09:00-18:00 (탄력 점포)",
}


@mcp.tool()
def branch_hours(branch: str) -> str:
    """영업점 이름(예: 강남)으로 영업점 운영 시간을 조회한다."""
    for name, hours in _BRANCHES.items():
        if name in branch:
            return f"{name} 영업점: {hours}"
    return f"영업점을 찾지 못했습니다. 조회 가능: {', '.join(_BRANCHES)}"


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
