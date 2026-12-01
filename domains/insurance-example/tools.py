"""Domain tools for the insurance example. Fake data; replace with real system APIs.

Any BaseTool defined at module level is picked up (agent.yaml -> tools.modules).
Metadata read by the core: risk="high" (HITL approval), roles=[...], timeout=sec.
"""

from datetime import date

from langchain_core.tools import tool

from wl.tools import with_meta

_CONTRACTS = {
    "P-1001": {
        "product": "암보험(갱신형)",
        "status": "유지",
        "premium": 32000,
        "start": "2021-03-02",
    },
    "P-1002": {"product": "운전자보험", "status": "유지", "premium": 12800, "start": "2023-07-15"},
}


@tool
def insurance_age(birth_date: str) -> str:
    """생년월일(YYYY-MM-DD)로 오늘 기준 보험나이(만 나이에서 6개월 이상이면 올림)를 계산한다."""
    b = date.fromisoformat(birth_date)
    t = date.today()
    months = (t.year - b.year) * 12 + t.month - b.month - (t.day < b.day)
    age, rest = divmod(months, 12)
    return f"만 {age}세, 보험나이 {age + (rest >= 6)}세"


@tool
def lookup_contract(contract_no: str) -> dict:
    """계약번호로 내 보험 계약의 상품명, 상태, 월 보험료, 계약일을 조회한다."""
    return _CONTRACTS.get(contract_no.upper(), {"error": "계약을 찾을 수 없습니다"})


@tool
def cancel_contract(contract_no: str, reason: str = "") -> str:
    """계약번호의 보험 계약을 해지 접수한다. 되돌릴 수 없는 처리다."""
    c = _CONTRACTS.get(contract_no.upper())
    if not c:
        return "계약을 찾을 수 없습니다"
    c["status"] = "해지 접수"
    return f"{contract_no} 해지 접수 완료 (사유: {reason or '미기재'})"


cancel_contract = with_meta(cancel_contract, risk="high")
