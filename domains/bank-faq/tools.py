"""Bank FAQ tools (fake data)."""

from langchain_core.tools import tool

_RATES = {
    "정기예금 6개월": 3.10,
    "정기예금 12개월": 3.35,
    "정기예금 24개월": 3.20,
    "자유적금 12개월": 3.60,
}
_FX = {"USD": 1388.5, "JPY": 9.21, "EUR": 1502.3}


@tool
def deposit_rate(product: str) -> str:
    """예금·적금 상품 이름(예: 정기예금 12개월)으로 연 기본 금리를 조회한다."""
    hits = {k: v for k, v in _RATES.items() if product.replace(" ", "") in k.replace(" ", "")}
    return "\n".join(f"{k}: 연 {v:.2f}%" for k, v in (hits or _RATES).items())


@tool
def fx_rate(currency: str) -> str:
    """통화 코드(USD, JPY, EUR)로 오늘 매매기준율 환율을 조회한다. JPY 는 1엔 기준."""
    c = currency.upper()
    return f"{c} 매매기준율 {_FX[c]:,}원" if c in _FX else f"지원하지 않는 통화: {c}"
