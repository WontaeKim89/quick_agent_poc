# White-label Agent Foundation

새 도메인 에이전트를 `agent.yaml` 과 도메인 tool · 프롬프트만 써서 띄우기 위한 공통 코드베이스다.
LangGraph · FastAPI · Azure 기준이고, 금융권(폐쇄망 · Private Endpoint) 프로젝트를 먼저 염두에 두었다.

프로젝트마다 LLM 게이트웨이, 스트리밍, 로그, 알림, RAG, HITL 을 처음부터 다시 만들던 걸 모듈로 나눠 두고,
설정에서 고르기만 하게 하는 게 목표다. 코어(`wl/`)에는 특정 업종 · 고객사 용어가 하나도 들어가지 않는다.
도메인 것은 전부 `domains/<이름>/` 아래에 있다.

## Quickstart

```bash
uv sync --extra serving                 # Python 3.13 (ag-ui 계열 패키지가 3.15 미지원)
cp env.example .env                     # 모델 주소 · 키 채우기

# 1) 임베딩 서버 (wt-e5, CPU)
uv run --extra serving uvicorn serving.embedding_server:app --port 8090

# 2) 예제 문서 인덱싱 (PDF 는 data/ 아래에만 둔다. 레포에 포함하지 않는다)
uv run python -m wl.knowledge.ingest data/docs/insurance --agent domains/insurance-example

# 3) 에이전트 API
APP_ENV=dev AGENT=domains/insurance-example uv run uvicorn wl.api:app --port 8000

# 4) 채팅 UI
cd ui && npm install && npm run dev     # http://localhost:5173 (AGENT_API=http://127.0.0.1:8000 로 프록시)
# 디버그 창까지 보려면 API 를 UI_DEBUG_WINDOW=true 로 띄우고 채팅 화면에서 Ctrl/⌘+Shift+D

# 다른 도메인으로 바꾸기: AGENT 만 바꾼다 (bank-faq 는 예제 MCP 서버를 먼저 띄운다)
uv run python domains/bank-faq/mcp_server.py &
AGENT=domains/bank-faq uv run uvicorn wl.api:app --port 8000

# 컨테이너: API 가 빌드된 UI 를 같은 주소로 서빙한다
docker build -t wl-agent . && docker run -p 8000:8000 -e AGENT=domains/bank-faq wl-agent
```

테스트 코드는 이 레포에 커밋하지 않는다. 로컬 `tests/` 에 두고 `uv run pytest` 로 돌린다(LLM 호출 없음, 가짜 모델 · 가짜 서버 · 로컬 Postgres).

## Design

포트(작은 인터페이스) + 어댑터(구현) 구조다. 포트는 함수 1~3개로 작게 두고, 어댑터는 포트마다
기본 1개 + 교체가 되는지 보여 주는 1개까지만 구현했다. 나머지는 아래 모듈 표에 "추가 방법만" 으로 남겨 두었다.

```
agent.yaml ─┐
config/{env}.yaml ─┼→ load_config() → Settings → build_agent() → LangGraph graph → AG-UI events → SSE
config/base.yaml ─┘                     │
                                        ├ LLM gateway (role → model)      ├ tool selector (embedding top-k)
                                        ├ embedding (wt-e5)               ├ knowledge (retrieve → Doc)
                                        ├ decision model                  ├ memory (checkpointer · store)
                                        └ guardrails · PII · HITL         └ logging · traceparent · alerts · tracing
```

그래프 모양은 패턴과 상관없이 같다.

```
guard_in (PII 마스킹 · 입력 가드레일) → <loop pattern> → guard_out (금지 표현 · PII 복원)
```

그래서 가드레일, PII, HITL, 스트리밍은 어떤 루프 패턴을 골라도 똑같이 붙는다.

판단 기준은 하나였다. "은행 FAQ 봇", "증권 리서치 요약" 으로 바꿨을 때 `wl/` 를 고칠 일이 생기면 그건 도메인 쪽에 있어야 할 코드다.
이 기준은 `domains/bank-faq` (tool 3개짜리 두 번째 도메인)를 `agent.yaml` 만으로 띄워서 확인했다.

## Decisions

| 결정 | 이유 |
|---|---|
| tool 은 registry 가 아니라 selector 를 포트로 둔다 (`select_tools(query, k)`) | tool 이 늘어도 프롬프트가 길어지지 않게 질문마다 필요한 tool 만 건넨다. 카탈로그는 selector 안에 있다. tool 수가 k 이하이면 고르지 않는다 |
| 임베딩 기본은 wt-e5 (`1T/wt-e5-small-ko-insurance-v1`, base `dragonkue/multilingual-e5-small-ko-v2`, 384차원) | 한국어 tool · 문서 검색 둘 다에 쓰고, CPU 로 돈다. 서빙은 OpenAI 호환 `/v1/embeddings` (`serving/embedding_server.py`) |
| query / passage 구분은 모델 이름 alias (`wt-e5-query`, `wt-e5-passage`) | 요청 본문에 필드를 더하면 게이트웨이를 거치며 사라질 수 있다. `model` 은 항상 살아남는다 |
| LLM 기본은 Microsoft Foundry 의 gpt-6-sol | 코드는 역할(`default`, `planner`, `judge`)로만 부른다. 개발 중에는 OpenAI 호환 로컬 모델을 같은 포트로 붙인다 |
| 스트리밍 형식은 AG-UI, 전송은 SSE | 이벤트 스키마를 새로 만들지 않는다. `ag-ui-protocol` 1.0 의 타입 · 인코더만 쓰고 LangGraph → AG-UI 변환은 직접 했다 (`wl/streaming.py` 한 파일) |
| `ag-ui-langgraph` 는 쓰지 않는다 | 0.1.0 이고 Python 3.15 미지원이다. 변환이 150줄 정도라 직접 두는 쪽이 의존성 위험이 작다. 패키지가 안정되면 `run_events` 하나만 바꾸면 된다 |
| HITL 은 AG-UI 표준 interrupt / resume 로 | `RUN_FINISHED(outcome=interrupt)` 로 멈추고 `RunAgentInput.resume` 으로 이어 간다. LangGraph `interrupt()` 와 1:1 로 맞는다 |
| traceparent 는 공용 HTTP 클라이언트 팩토리에서 직접 넣는다 | 자동 계측에만 맡기면 SDK 가 따로 만든 클라이언트에서 빠진다. `make_http_client()` 요청 훅이 넣는다. HTTP 가 아닌 출구는 DB = psycopg 계측(SQL 주석), MCP stdio = 요청 `_meta`, 큐 = 메시지 carrier. 로컬 누락 검사가 출구마다 trace id 를 확인한다 |
| Azure AI Search 는 SDK 대신 REST | SDK 는 자기 HTTP 파이프라인을 써서 traceparent 가 빠진다. 검색 · 색인 요청 두 개라 REST 로 충분하다 |
| 지식 접근은 `retrieve(query, filters) -> list[Doc]` 하나 | RAG 는 첫 어댑터일 뿐이다. ontology · SQL view · 웹 검색도 같은 포트로 붙고, 에이전트와 UI 는 `Doc` 만 본다 |
| 인덱싱은 Durable Functions 구조 (오케스트레이터 → parse · chunk · embed · index activity) | 단계마다 재시도와 진행 상태가 따로 남는다. 단계 함수는 `wl/knowledge/ingest.py` 에 두고, 로컬에서는 같은 함수를 순서대로 부른다 |
| 설정 치환은 YAML 파싱 전 텍스트 단계에서 | `${VAR:-default}` 를 flow 매핑(`{a: ${X}}`) 안에서도 쓸 수 있게. docker-compose 와 같은 방식이다 |

## Repository Layout

```
wl/                      공통 코어 (도메인 용어 없음)
  config.py              설정 조립: base ← {env} ← agent.yaml ← 환경 변수
  agent.py               어댑터 조립 build_agent()
  llm.py                 LLM 게이트웨이 get_llm(role)
  embedding.py           Embedder 포트 + OpenAI 호환 어댑터
  decision.py            Decision 모델 (전용 서버 · LLM 분류기)
  tools.py               tool selector · 도메인 tool 로딩 · MCP
  loops.py               루프 패턴 6종 + guard · approve · tools 노드
  memory.py              체크포인터 · 장기 기억 store
  guardrails.py  pii.py  가드레일 · 개인정보 마스킹
  streaming.py           LangGraph → AG-UI 변환, RunHub (취소 · 재연결 · heartbeat)
  api.py                 FastAPI create_app()
  eval.py                골든셋 러너
  knowledge/             stores.py (retrieve · upsert), ingest.py (parse · chunk · embed · index)
  obs/                   log.py · trace.py · tracing.py · alerts.py
  prompts/               중립 기본 프롬프트 (*.j2)
config/                  base.yaml · dev.yaml · staging.yaml · prod.yaml
domains/
  insurance-example/     예제 1: 약관 · 사업방법서 RAG + 계약 tool (HITL 포함)
  bank-faq/              예제 2: tool 3개짜리 은행 FAQ (코어 수정 없이 교체되는지 확인용)
serving/                 wt-e5 임베딩 서버
indexer/                 Azure Durable Functions 인덱서 (같은 단계 함수를 activity 로)
ui/                      AG-UI 채팅 화면 (테마 토큰으로 화이트라벨)
infra/                   staging Terraform (사설망 · Container Apps · Foundry · AI Search · Postgres · Langfuse VM), bootstrap · ops 스크립트
data/                    (gitignore) 문서 원본 · 로컬 인덱스
```

## agent.yaml

새 도메인에서 쓰는 파일은 이것 하나와 `tools.py`, `prompts/`, `golden.jsonl` 이다.
모델 주소 · 키 같은 환경 값은 `config/{env}.yaml` 과 환경 변수에 있고, 도메인 파일에는 넣지 않는다.

```yaml
app:
  name: 은행 FAQ 도우미
  description: 예금 · 대출 · 카드 상품 FAQ 와 영업점 정보를 안내한다.

loop:
  pattern: react            # react | plan_execute | router | workflow | reflexion | supervisor

tools:
  modules: [tools]          # domains/<이름>/tools.py 의 BaseTool 을 모두 읽는다
  k: 4                      # 질문마다 건넬 tool 수
  always: []                # 항상 붙일 tool (상담원 연결 등)
  mcp:                      # MCP 서버의 tool 이 같은 카탈로그로 들어온다
    crm: {transport: streamable_http, url: "${CRM_MCP_URL}"}

knowledge:
  sources:
    - name: search_faq
      description: 예금 · 대출 · 카드 FAQ 에서 금리, 한도, 수수료 규정을 찾는다.
      store: local          # local | azure_ai_search
      index: bank-faq
      top_k: 5
      min_score: 0.25       # 이보다 낮으면 근거 없음으로 보고 답하지 않는다

agents: []                  # router · supervisor 패턴에서 쓰는 하위 에이전트 (name, description, tools)

guardrails:
  banned_output: ["원금\\s*보장", "확정\\s*수익"]
  topic: {labels: {업무: "은행 상품 · 서비스 질문", 기타: "그 외"}, block: [기타], min_confidence: 0.8}

hitl:
  approve_tools: [transfer]   # metadata risk=high 인 tool 도 자동으로 승인 대상

memory: {long_term: true}     # remember · recall tool 을 붙인다

ui:
  brand: 은행 FAQ
  greeting: 상품 FAQ 를 근거로 답해 드려요.
  theme: {accent: "#1B64DA", accent_ink: "#FFFFFF", radius: 12}
  suggestions: [정기예금 중도해지 이율은?, 가까운 영업점 알려줘]
```

tool 은 평범한 LangChain `@tool` 이다. 코어가 읽는 메타데이터는 세 개뿐이다.

```python
@tool
def transfer(to_account: str, amount: int) -> str:
    """내 계좌에서 다른 계좌로 이체한다."""
    ...

transfer = with_meta(transfer, risk="high", roles=["customer"], timeout=10)
```

## New domain checklist

1. `domains/<이름>/` 를 만들고 `agent.yaml` 을 복사한다. `app`, `ui`, `knowledge.sources[].description` 부터 고친다.
2. `tools.py` 에 `@tool` 을 쓴다. 되돌릴 수 없는 동작은 `risk="high"` 를 붙인다 (HITL 승인으로 자동 연결).
3. tool docstring 이 곧 selector 의 검색 대상이다. "무엇을 입력하면 무엇을 돌려주는지" 한 문장으로 쓴다.
4. 문서가 있으면 `python -m wl.knowledge.ingest <폴더> --agent domains/<이름>` 으로 인덱싱한다.
5. 말투 · 금지 표현이 다르면 `prompts/system.j2` 를 두고 덮어쓴다. 없으면 코어 기본값을 쓴다.
6. `golden.jsonl` 에 질문 10~30개를 적고 `python -m wl.eval domains/<이름>` 으로 기준 점수를 남긴다.
7. 임베딩 모델(wt-e5)이 그 도메인에서 충분한지 골든셋으로 먼저 확인한다. 부족하면 `embedding` 블록만 바꾸고 전체 재인덱싱한다.
8. `AGENT=domains/<이름>` 으로 띄운다. 코어(`wl/`)를 고치고 싶어지면, 그 코드가 정말 모든 도메인에 필요한지 먼저 본다.

## Adding or swapping a technology

새 모델 · 벡터DB · 메신저가 나왔을 때 순서다.

1. 어느 포트에 해당하는지 찾는다 (아래 모듈 표의 `포트`). 포트에 안 맞으면 새 포트를 만들기 전에, 기존 포트의 어댑터로 표현되는지 먼저 본다.
2. 어댑터 클래스 하나를 해당 모듈 파일에 추가하고 모듈의 `PROVIDERS` / `STORES` / `NOTIFIERS` / `SELECTORS` 사전에 이름을 등록한다.
3. 밖으로 HTTP 를 부르면 반드시 `make_http_client()` 로 클라이언트를 만든다. SDK 가 `http_client` 인자를 받으면 그걸로 넘기고, 안 받으면 REST 로 부른다. 로컬 traceparent 누락 검사에 출구 한 줄을 추가한다. HTTP 가 아닌 출구(DB, stdio, 큐)는 `wl/obs/trace.py` 의 `inject_headers()` / 계측 라이브러리 한 곳으로 넣는다.
4. `config/base.yaml` 또는 `agent.yaml` 에서 `provider: <새 이름>` 으로 바꾼다. 코드의 다른 곳은 고치지 않는다.
5. 품질이 걸린 교체(LLM, 임베딩, decision 모델)는 골든셋을 돌려 이전 점수와 비교한다. 임베딩을 바꾸면 인덱스 이름에 `model_id` 가 들어가 있어서 기존 인덱스와 섞이지 않는다. 전체 재인덱싱이 필요하다.
6. README 의 모듈 표에서 해당 행을 "구현" 으로 바꾼다.

예: Qdrant 를 붙인다면 `wl/knowledge/stores.py` 에 `retrieve` · `upsert` 를 가진 `QdrantStore` 를 만들고 `STORES["qdrant"]` 에 등록한 뒤 `knowledge.sources[].store: qdrant` 로 바꾼다.

## MCP and ontology

- MCP: `tools.mcp` 에 서버를 적으면 시작할 때 `langchain-mcp-adapters` 로 tool 을 받아 selector 카탈로그에 넣는다. 도메인 tool 과 똑같이 top-k 선택 · 권한 · HITL 대상이 된다. HTTP 방식(`streamable_http`)은 `make_http_client` 를 넘겨서 traceparent 가 MCP 서버 로그까지 이어진다. stdio 방식은 헤더가 없어서 요청 `params._meta.traceparent` 로 넣는다(`ClientSession.call_tool` 래퍼 한 곳).
- Ontology: 지금은 구현하지 않았다. 붙일 자리는 `knowledge.sources` 다. `retrieve(query, filters) -> list[Doc]` 를 구현한 `OntologyStore` (예: 그래프 DB 에서 엔티티 · 관계를 찾아 `Doc(text=관계 설명, metadata={entity_id ...})` 로 돌려줌)를 `STORES` 에 등록하면, 에이전트에는 `search_<이름>` tool 로 나타나고 출처 패널에도 그대로 뜬다. 엔티티 단위 질의(예: "A 상품과 같은 담보를 가진 상품")를 tool 로 따로 열고 싶으면 도메인 `tools.py` 에 두면 된다. 코어의 포트 모양은 바꿀 필요가 없다.

## Modules

카탈로그의 25개 모듈이다. "이 레포" 열이 현재 상태다. "추가 방법만" 인 행은 위 "Adding or swapping a technology" 순서대로 붙이면 된다.

### 코어 런타임

#### 루프 패턴 (`loop`, 1차)

에이전트가 생각하고 tool 을 부르는 순서를 정하는 틀이다. 패턴마다 LangGraph 서브그래프 하나로 만들고, 모두 같은 State 모양을 써서 설정 한 줄로 바꾼다.

포트: `build_graph(cfg) -> CompiledStateGraph`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| ReAct (기본) | tool 3~10개, 한두 번 조회하고 답하는 대부분의 POC | LangGraph prebuilt agent + ToolNode | 구현 · wl/loops.py build_react |
| Plan & Execute | 단계가 5개 이상이고 순서가 중요할 때. 계획을 사용자에게 먼저 보여줘야 할 때 | planner 노드 → executor 루프 → replan | 구현 · wl/loops.py build_plan_execute |
| Router | 업무 유형이 뚜렷하게 갈릴 때(조회 · 상담 · 가입). 유형마다 다른 서브그래프로 보낸다 | Decision 모델 + conditional edge | 구현 · wl/loops.py build_router |
| Workflow (고정 순서) | 규제 때문에 순서가 바뀌면 안 되거나, 같은 입력에 같은 경로가 나와야 할 때 | StateGraph 고정 엣지. LLM 은 각 단계 안에서만 | 구현 · wl/loops.py build_workflow |
| Reflexion (검토 후 재시도) | 수치 · 약관처럼 틀리면 안 되는 답. 지연이 약 2배가 되는 걸 감수할 때 | 검증 노드 + 재시도 횟수 상한 | 구현 · wl/loops.py build_reflexion |
| Supervisor 멀티 에이전트 | 전문 영역이 3개 이상이라 프롬프트 하나에 다 못 넣을 때 | supervisor 노드 + 하위 에이전트 서브그래프 | 구현 · wl/loops.py build_supervisor |

- 재시도 · 반복에는 반드시 상한을 둔다(recursion_limit, 단계 수). 상한에 걸리면 WARNING 로그와 함께 지금까지의 결과로 답한다.

#### LLM 게이트웨이 (`llm`, 1차)

모델 제공사가 바뀌어도 에이전트 코드는 그대로 두기 위한 창구다. 코드에서는 모델 이름 대신 역할(planner, answer, summary)로 부른다.

포트: `get_llm(role: str) -> BaseChatModel`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| Microsoft Foundry 어댑터 (gpt-6-sol) (기본) | 항상 쓴다. 개발 · 데모는 개인 구독에 올린 배포를 쓴다 | 배포 이름 gpt-6-sol · langchain-openai 클라이언트 | 구현 · wl/llm.py _foundry |
| 고객사 구독 전환 | 고객 데이터가 들어가는 프로젝트. 코드는 그대로 두고 주소만 바꾼다 | 설정의 endpoint · 배포 이름 + Private Endpoint · Managed Identity | 구현 · 설정만 (endpoint · deployment) |
| OpenAI 호환 어댑터 (vLLM) | 폐쇄망 · 온프렘에서 Qwen 같은 오픈 모델을 직접 서빙할 때 | ChatOpenAI(base_url=…) | 구현 · wl/llm.py _openai_compat |
| LiteLLM 프록시 어댑터 | 여러 모델을 주소 하나로 묶고 키 · 예산을 중앙에서 관리할 때 | LiteLLM proxy | 추가 방법만 |
| fallback 체인 | 주 모델이 429 · 5xx · 타임아웃일 때 다른 모델로 넘길 때 | with_fallbacks, 발동 시 WARNING 로그 | 구현 · llm.fallback |
| 재시도 · 타임아웃 | 일시 오류를 요청 실패로 만들지 않으려 할 때 | 지수 백오프 + 최대 횟수, 호출별 timeout | 구현 · llm.max_retries · timeout |
| 구조화 출력 | 분류 · 추출 결과를 코드가 바로 읽어야 할 때 | with_structured_output(json_schema, strict) | 구현 · get_llm(schema=...) |
| 토큰 · 비용 집계 | 프로젝트 · 사용자별 사용량을 봐야 할 때 | 콜백에서 usage_metadata 수집 → 메트릭 | 구현 · wl/obs/tracing.py → run.finish 로그 · RUN_FINISHED.usage |

- 오픈 모델은 서빙 엔진마다 tool_choice · thinking 옵션 지원이 다르다. 어댑터마다 호환 점검 스크립트(스트리밍, tool_choice, json_schema)를 같이 둔다.

#### Decision 모델 (`decision`, 1차)

글을 생성하지 않고 판정만 하는 작은 모델이다. 문장을 넣으면 라벨과 라벨별 확률이 나온다. LLM 에게 물어볼 때보다 빠르고 싸고, 같은 입력에 같은 답이 나와서 분기 조건으로 쓰기 좋는다.

포트: `decide(text, labels) -> Decision(label, probabilities)`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 전용 decision 모델 어댑터 (기본) | 운영에서 확률 임계값(예: 0.9 이상만 통과)으로 분기해야 할 때 | decision 모델 서버 HTTP 호출 | 구현 · wl/decision.py DecisionServer |
| LLM 분류기 어댑터 | 전용 모델이 아직 없는 POC 초반 | 구조화 출력으로 라벨 1개 선택 | 구현 · wl/decision.py LLMDecision |
| 임베딩 유사도 분류기 | 라벨마다 예시 문장 몇 개만 있고 학습 없이 시작할 때 | Embedding 모듈 + 코사인 유사도 | 추가 방법만 |
| 규칙 분류기 | 금칙어처럼 100% 확실해야 하는 판정 | 정규식 · 키워드 사전 | 추가 방법만 |

- 쓰는 곳: 의도 라우팅, 가드레일 판정, 검색이 필요한지 여부, 답변 근거가 충분한지, 사람 승인으로 올릴지.

- 모델이 바뀌면 확률 분포가 달라진다. 임계값은 코드에 쓰지 않고 설정에 두고, 모델을 바꿀 때마다 골든셋으로 다시 맞춘다.

#### Embedding 모델 (`embedding`, 1차)

문장을 숫자 벡터로 바꾸는 모델이다. 검색뿐 아니라 캐시 · tool 고르기 · 분류기에서도 같이 쓰기 때문에 LLM 과 따로 떼어 모듈로 둔다.

포트: `embed_documents(texts) / embed_query(text), model_id, dimension`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| wt-e5 어댑터 (기본) | 항상 쓴다. 한국어 문서 검색과 tool 선택에 같이 쓴다 | 1T/wt-e5-small-ko-insurance-v1 (384차원) · OpenAI 호환 /v1/embeddings 로 서빙 | 구현 · wl/embedding.py + serving/embedding_server.py |
| Azure OpenAI 임베딩 어댑터 | 보험 밖 도메인에서 wt-e5 검색 품질이 기준에 못 미칠 때 | text-embedding-3 계열 | 구현 · 설정만 (같은 openai_compat 어댑터) |
| 긴 문서용 로컬 임베딩 어댑터 | 조각 하나가 수천 토큰이라 작은 모델에 다 안 들어갈 때 | KURE 계열 · BGE-M3 를 같은 규격으로 서빙 | 추가 방법만 |
| 캐시 래퍼 | 같은 문서를 여러 번 인덱싱하거나 개발 중 반복 실행할 때 | CacheBackedEmbeddings + Redis · 파일 | 추가 방법만 |
| 배치 · 속도 제한 래퍼 | 문서 수만 건을 한 번에 넣을 때 | 배치 크기 · 동시성 · 재시도 설정 | 구현 · batch_size |

- 임베딩 모델을 바꾸면 벡터 공간이 달라져서 기존 인덱스를 못 쓴다. 전체 재인덱싱이 필요하니 인덱스 이름에 model_id 를 넣어 섞이지 않게 한다.

- wt-e5 는 보험 문서로 맞춘 모델이다. 은행 · 증권 같은 다른 도메인에서는 골든셋으로 검색 품질을 먼저 확인한다.

- 질문용 · 문서용 구분은 요청 본문의 추가 필드가 아니라 모델 이름으로 한다. 추가 필드는 게이트웨이를 거치면서 사라질 수 있다.

#### Tool selector (`tool`, 1차)

질문마다 지금 필요한 tool 만 골라 모델에게 건네는 층이다. tool 이 늘어도 프롬프트가 길어지지 않고, 엉뚱한 tool 을 고르는 일이 줄는다. 고를 대상인 tool 목록(카탈로그)은 selector 안에 둔다.

포트: `select_tools(query, k) -> list[BaseTool]`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 임베딩 top-k 선택 (기본) | 항상 쓴다. tool 설명을 벡터로 바꿔 두고 질문과 가까운 k개만 건넨다 | wt-e5 + 코사인 유사도 | 구현 · wl/tools.py EmbeddingTopKSelector |
| 2단 선택 (검색 → 판정) | 후보 안에는 정답이 있는데 1등이 자주 틀릴 때 | top-k 후보 → Decision 모델 또는 LLM 이 최종 선택 | 추가 방법만 |
| 카테고리 라우팅 | tool 이 업무 영역별로 뚜렷하게 나뉠 때 | Decision 모델 라벨 → 영역별 tool 묶음 | 추가 방법만 |
| 고정 tool | 되묻기 · 상담원 연결처럼 어떤 질문에도 있어야 하는 tool | 선택 결과에 항상 추가 | 구현 · tools.always |
| tool 카탈로그 (기본) | selector 가 고를 대상 목록이다. 권한 · 위험도 · timeout 을 함께 적어 둔다 | @tool + 메타데이터, 시작할 때 설명을 임베딩 | 구현 · BaseTool.metadata (risk · roles · timeout) |
| MCP 클라이언트 | 사내 시스템이 MCP 서버로 제공되거나 tool 을 여러 에이전트가 공유할 때 | langchain-mcp-adapters → 카탈로그에 등록 | 구현 · wl/tools.py load_mcp_tools |
| 오류 처리 래퍼 | tool 실패를 모델에게 돌려줘 다른 방법을 시도하게 할 때 | ToolNode 오류 처리 + timeout + 재시도 | 구현 · wl/loops.py tools_node |
| 위험 tool 표시 | 이체 · 해지처럼 되돌릴 수 없는 동작 | HITL 모듈로 자동 연결 | 구현 · metadata risk=high → HITL |

- 2단 선택의 정확도는 1단 검색이 후보 안에 정답을 넣는 비율을 넘지 못한다. k 와 검색 모델부터 맞춘다.

- tool 설명 문장이 곧 검색 대상이다. 설명을 고치면 임베딩도 다시 만든다.

- tool 수가 k 이하이면 고르지 않고 전부 건넨다.

#### State · Memory (`memory`, 1차)

대화 중간 상태를 저장해 끊긴 곳에서 다시 시작하게 하고, 길어진 대화를 줄이고, 사용자에 대해 기억할 것을 보관한다.

포트: `get_checkpointer(cfg) / get_store(cfg)`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| Postgres 체크포인터 (기본) | 운영 · 스테이징. HITL 과 재연결에 필요한다 | AsyncPostgresSaver | 구현 · wl/memory.py |
| 메모리 체크포인터 | 로컬 개발 · 단위 테스트 | InMemorySaver | 구현 · wl/memory.py |
| Redis 체크포인터 | 세션이 짧고 만료(TTL)가 필요한 상담형 | langgraph-checkpoint-redis | 추가 방법만 |
| 대화 줄이기 | 턴이 길어져 토큰 한도에 가까워질 때 | trim_messages 또는 요약 노드 | 구현 · trim_messages (memory.max_context_tokens) |
| 장기 기억 store | 사용자 선호 · 지난 상담 내용을 다음 세션에 써야 할 때 | PostgresStore + 임베딩 검색 | 구현 · wl/memory.py remember · recall |

#### Prompt 관리 (`prompt`, 2차)

프롬프트를 코드에서 떼어 버전으로 관리하고, 도메인별 페르소나 · 용어 · 금지 표현을 묶음으로 끼워 넣는다.

포트: `prompts.render(name, **vars) -> str`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 파일 템플릿 + git (기본) | 개발자가 프롬프트를 고치는 대부분의 프로젝트 | YAML + Jinja2 | 구현 · wl/prompts/*.j2 |
| Langfuse 프롬프트 관리 | 기획자 · 현업이 배포 없이 문구를 바꾸거나 A/B 비교를 할 때 | Langfuse prompt 버전 · 라벨 | 추가 방법만 |
| 도메인 pack | 고객사마다 말투 · 용어집 · 금지 표현이 다를 때 | domains/<프로젝트>/prompts/ | 구현 · domains/<이름>/prompts/ |


### 지식

#### 문서 수집 (Ingestion) (`ingest`, 2차)

문서를 읽어 조각으로 나누고, 권한 · 시행일 같은 정보를 붙여 검색 인덱스에 넣는 과정이다.

포트: `ingest(source) -> list[Chunk]`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| Azure Document Intelligence 파서 (기본) | 스캔본 · 표가 많은 PDF | prebuilt-layout | 추가 방법만 |
| 오픈소스 파서 | 폐쇄망이라 외부 API 를 못 쓸 때 | Docling · unstructured | 구현 · wl/knowledge/ingest.py parse (PyMuPDF) |
| HWP · HWPX 파서 | 국내 금융 · 공공 문서 | hwpx XML 파싱, hwp 는 변환 후 처리 | 추가 방법만 |
| 재귀 청킹 (기본) | 구조가 뚜렷하지 않은 일반 문서 | RecursiveCharacterTextSplitter | 구현 · wl/knowledge/ingest.py chunk |
| 구조 청킹 | 약관 · 규정처럼 조 · 항 단위로 인용해야 할 때 | 제목 계층 기준 분할 | 추가 방법만 |
| parent-child 청킹 | 작은 조각으로 찾고 답은 넓은 문맥으로 써야 할 때 | 작은 청크 색인 + 부모 문단 반환 | 추가 방법만 |

- 조각마다 문서 권한(ACL), 시행일, 버전을 메타데이터로 꼭 남긴다. 뒤에서 권한 필터와 최신본 선택에 쓴다.

#### 검색 (Retrieval) (`retrieval`, 2차)

질문에 맞는 문서 조각을 찾아오는 부분이다. 저장소와 검색 전략을 따로 바꿀 수 있게 둔다.

포트: `retrieve(query, filters) -> list[Doc]`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| Azure AI Search 어댑터 (기본) | Azure 환경. 하이브리드 · 재정렬 · 권한 필터를 한 번에 쓸 때 | hybrid + semantic ranker + filter | 구현 · wl/knowledge/stores.py AzureAISearchStore |
| pgvector 어댑터 | 이미 Postgres 가 있고 문서가 수십만 건 이하일 때 | langchain-postgres | 추가 방법만 |
| Qdrant · Milvus 어댑터 | 온프렘에서 대규모로 돌릴 때 | 각 클라이언트 | 추가 방법만 |
| 하이브리드 검색 (기본) | 상품명 · 코드처럼 글자가 정확히 맞아야 하는 질문 | 키워드(BM25) + 벡터 점수 결합 | 구현 · BM25 + 벡터 (RRF / Azure hybrid) |
| 재정렬 (reranker) | 찾아온 상위 문서 중 진짜 맞는 것만 추려야 할 때 | bge-reranker · Azure semantic ranker | 추가 방법만 |
| 질문 다시 쓰기 | 여러 턴 대화에서 '그거', '아까 말한 것' 을 풀어야 할 때 | 대화 이력으로 독립 질문 생성 | 추가 방법만 |
| 다중 질의 · HyDE | 질문이 짧고 모호해 한 번 검색으로 못 찾을 때 | 질문 변형 여러 개 → 결과 합치기 | 추가 방법만 |
| 메타 필터 | 날짜 · 상품군 · 부서로 범위를 좁혀야 할 때 | 질문에서 필터 조건 추출 | 구현 · retrieve(filters=...) |

#### 근거 · 정형 데이터 (`grounding`, 2차)

답이 어떤 문서에서 나왔는지 보여 주고, 근거가 없으면 지어내지 않게 한다. 표 형태 데이터는 조회 tool 로 다룬다.

포트: `cite(answer, docs) / is_grounded(answer, docs)`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 출처 표기 (기본) | 항상 쓴다. 금융 답변에는 근거 조항이 따라와야 한다 | 청크 id → 문서명 · 조항 · 페이지 | 구현 · tools_node 의 [n] 번호 + 출처 패널 |
| 근거 부족 시 거절 | 검색 점수가 낮거나 문서에 답이 없을 때 | 점수 임계값 또는 Decision 모델 | 구현 · knowledge min_score |
| Text2SQL tool | 상품 · 계약 DB 를 자연어로 조회할 때 | 읽기 전용 계정 + 허용 테이블 목록 + 행 수 제한 | 추가 방법만 |
| 사내 API 조회 tool | 이미 조회 API 가 있을 때. SQL 보다 먼저 고려한다 | OpenAPI 스펙 → tool | 추가 방법만 |


### 인터페이스

#### Streaming (`streaming`, 1차)

답을 글자 단위로 흘려 보내고, 지금 무슨 단계인지도 함께 알린다. 프론트와 주고받는 이벤트 모양을 하나로 고정해 두는 게 핵심이다.

포트: `stream(request) -> AsyncIterator[Event]`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| SSE 전송 (기본) | 서버에서 화면으로만 흘려 보내면 되는 채팅. 프록시 · 방화벽을 잘 통과한다 | FastAPI StreamingResponse | 구현 · wl/api.py |
| WebSocket 전송 | 음성이나 말하는 도중 끼어들기처럼 양방향이 필요할 때 | FastAPI WebSocket | 추가 방법만 |
| AG-UI 이벤트 규격 (기본) | 항상 쓴다. 글자 · tool 호출 · 상태 · 승인 요청을 표준 이벤트로 보내서 화면 쪽을 바꿔 끼울 수 있다 | AG-UI (TEXT_MESSAGE · TOOL_CALL · STATE · RUN 이벤트) · ag-ui-langgraph | 구현 · wl/streaming.py |
| 진행 이벤트 | '문서 검색 중' 처럼 단계를 화면에 보여줄 때 | astream(stream_mode=[messages, updates, custom]) + get_stream_writer | 구현 · STEP · STATE_SNAPSHOT |
| 취소 | 사용자가 중지를 누르거나 창을 닫았을 때 모델 호출을 멈춰 비용을 아낄 때 | 연결 끊김 감지 → task cancel | 구현 · RunHub.cancel + 연결 끊김 grace |
| 재연결 | 모바일처럼 연결이 자주 끊기는 환경 | Last-Event-ID + 체크포인터 | 구현 · Last-Event-ID + RunHub 버퍼 |
| heartbeat | tool 이 오래 걸려 한동안 보낼 글자가 없을 때 | 15초마다 빈 이벤트 | 구현 · SSE 주석 ping |
| 스트리밍 중 출력 검사 | 흘려 보내는 도중에도 금지 표현을 막아야 할 때 | 문장 단위로 모아 검사 후 전송 | 추가 방법만 |

- Azure Container Apps 는 응답이 240초 동안 조용하면 연결을 끊는다. heartbeat 로 막는다.

- AG-UI 는 통로가 아니라 그 안에 담는 메시지 형식이다. 전송(SSE · WebSocket)은 그대로 바꿔 끼운다. 패키지가 아직 0.0.x 라서 어댑터 한 곳에서만 부른다.

- 중간 프록시가 응답을 모았다가 한 번에 내보내면 스트리밍이 안 된다. X-Accel-Buffering: no 헤더와 프록시 버퍼링 해제를 확인한다.

#### API 서버 · 인증 (`api`, 1차)

에이전트를 HTTP 로 여는 껍데기다. 인증, 고객사 구분, 요청 ID 부여를 여기서 끝낸다.

포트: `create_app(cfg) -> FastAPI`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| FastAPI 앱 팩토리 (기본) | 항상 쓴다 | /chat, /chat/stream, /healthz, /readyz | 구현 · wl/api.py create_app |
| Entra ID 인증 (기본) | 사내 사용자 로그인(SSO)이 필요한 운영 | JWT 서명 · audience 검증 | 추가 방법만 |
| API 키 인증 | POC · 서버 간 호출 | 헤더 키 대조 | 구현 · api.auth: api_key |
| 멀티테넌트 | 고객사마다 설정 · 인덱스 · 프롬프트를 나눌 때 | tenant_id → 설정 · 인덱스 이름 | 추가 방법만 |
| 전역 예외 처리기 | 항상 쓴다. 에러를 한곳에서 로그 · 알림으로 보낸다 | exception handler → Logging · 에러 알림 | 구현 · exception handler → 알림 |

#### 사람 승인 (HITL) (`hitl`, 2차)

에이전트가 멈추고 사람의 확인을 기다리는 단계다. 승인 · 수정 · 거절 세 가지 응답을 받는다.

포트: `request_approval(action) -> Approved | Edited | Rejected`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 위험 tool 앞 승인 (기본) | 되돌릴 수 없는 동작을 실행하기 전 | interrupt() + Command(resume=…) | 구현 · wl/loops.py approve_node |
| 금액 · 건수 임계 승인 | 정해 둔 한도를 넘는 처리 | 설정의 한도 값과 비교 | 추가 방법만 |
| 확신 낮을 때 승격 | Decision 모델 확률이 임계값보다 낮을 때 | 상담원 화면으로 넘기기 | 추가 방법만 |

- 멈춘 상태를 저장해야 하니 체크포인터가 반드시 있어야 한다.

#### 채팅 UI (`ui`, 2차)

고객사마다 로고 · 색 · 문구만 설정으로 바꿔 내놓는 화면이다.

포트: `theme.json + 스트림 이벤트 렌더러`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 테마 토큰 (기본) | 고객사 CI 에 맞춰야 할 때 | 로고 · 색 · 서체 · 인사말을 설정 파일로 | 구현 · ui/ + agent.yaml ui.theme |
| 이벤트 렌더러 | 항상 쓴다. AG-UI 이벤트를 그대로 그린다 | 토큰, 단계 표시, tool 진행, 승인 카드 | 구현 · ui/ |
| 근거 패널 · 피드백 | 답의 출처를 보여 주고 평가를 받을 때 | 답변 카드 안의 근거 문서 · 확인한 정보, 좋다 · 싫다 → 평가 데이터 | 구현 · ui/ + /agent/feedback |
| 디버그 창 | 개발 · staging 에서 질문별 실행을 볼 때. 최종 사용자 화면에는 안 나온다 | `/debug/` 별도 창(Ctrl/⌘+Shift+D 또는 숨김 버튼), 메인 창 이벤트를 BroadcastChannel 로 실시간 수신, 질문별 타임라인 · tool 입력/결과 · 첫 토큰 · 토큰 · trace_id · 오류 상세, 「Langfuse 따라가기」(이름 있는 창 하나를 질문마다 그 trace 로 이동) | 구현 · ui/src/debug.tsx + `ui.debug_window` |

- 메인 화면은 최종 사용자용만 그린다. 진행 단계(질문 이해 → 문서 찾기 → 답변 작성), 근거 문서, 승인 카드, 오류 · 취소 · 재연결 안내까지. trace_id · tool 원문 · ms · 토큰은 디버그 창에만 있다.
- 처음엔 OS 설정과 상관없이 라이트로 연다. 다크를 고르면 그 선택만 브라우저에 기억한다.
- 설정: `ui.debug_window`(코어 기본 `false`, `config/staging.yaml` 은 `true`), `ui.langfuse_url` · `ui.langfuse_project`(비면 따라가기 토글만 숨김). 꺼진 환경은 단축키 · 버튼이 없고 `/debug/` 도 404 다. 사용자 말로 보일 tool · 승인 항목 이름은 도메인 `ui.tool_labels` · `ui.field_labels` 에 적는다.
- 디버그 창은 같은 브라우저 · 같은 주소의 메인 창이 받은 이벤트만 본다(서버 추가 없음). 메인 창이 최근 질문 20개의 이벤트를 메모리에 들고 있다가, 디버그 창을 늦게 열면 지난 기록을 한 번에 넘긴다. 메인 창을 새로고침하면 기록은 새로 시작하고 전체 이력은 Langfuse 에 있다.
- Langfuse 창은 토글을 켜는 클릭에서 먼저 열어 둔다(팝업 차단 회피). 그 뒤엔 그 창의 주소만 바꾼다. iframe 은 Langfuse 로그인 쿠키 때문에 쓰지 않는다.


### 신뢰 · 안전

#### 가드레일 (`guardrail`, 2차)

모델에 들어가는 말과 나오는 말을 검사한다. 그래프의 앞뒤 노드로 끼워 넣어 어떤 루프 패턴에도 붙는다.

포트: `check_input(text) / check_output(text) -> Pass | Block(reason)`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 프롬프트 인젝션 탐지 (기본) | 외부 문서 · 사용자 입력이 지시를 바꾸려 할 수 있을 때 | Azure AI Content Safety Prompt Shields 또는 Decision 모델 | 구현 · wl/guardrails.py (정규식 + Decision 라벨) |
| 주제 이탈 차단 | 업무 범위 밖 질문에 답하면 안 될 때 | Decision 모델 라벨 | 구현 · guardrails.topic |
| 금지 표현 필터 (기본) | 투자 권유 · 단정 표현처럼 쓰면 안 되는 문구 | 규칙 사전 (도메인 pack) | 구현 · guardrails.banned_output |
| 근거 일치 검사 | 답이 검색 문서와 다른 내용을 말하는지 볼 때 | Azure groundedness detection 또는 판정 모델 | 추가 방법만 |

#### 개인정보 마스킹 (`pii`, 2차)

주민번호 · 계좌 · 카드 · 전화번호를 모델과 로그에 보내기 전에 가린다.

포트: `mask(text) -> (masked, mapping) / unmask(text, mapping)`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 정규식 + 검증식 (기본) | 형식이 정해진 번호(주민번호, 카드, 계좌, 전화) | 패턴 + 체크섬(카드는 Luhn) | 구현 · wl/pii.py |
| Presidio | 이름 · 주소처럼 형식이 없는 정보까지 잡아야 할 때 | Presidio + 한국어 인식기 추가 | 추가 방법만 |
| Azure AI Language PII | 직접 운영하지 않고 관리형으로 쓸 때 | PII detection API | 추가 방법만 |
| 되돌릴 수 있는 치환 | 모델에는 가리고 사용자에게는 원래 값으로 보여줄 때 | <계좌_1> 로 바꾸고 세션에 대응표 보관 | 구현 · pii.mask / unmask |
| 되돌릴 수 없는 마스킹 | 로그 · 트레이스 · 알림처럼 원문이 필요 없는 곳 | 일부 자리만 남기고 가림 | 구현 · pii.redact (로그 · 알림) |

- 적용 지점 네 곳: 모델로 보내기 전, 로그에 쓰기 전, 트레이스를 내보내기 전, 알림을 보내기 전.

#### 권한 · 감사 로그 (`authz`, 2차)

누가 무엇을 할 수 있는지 막고, 누가 무엇을 물었고 어떤 근거로 답했는지 남긴다.

포트: `can(user, action) / audit.record(event)`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 역할별 tool 권한 (기본) | 직무에 따라 쓸 수 있는 tool 이 다를 때 | 역할 → 허용 tool 목록 (registry 메타) | 구현 · metadata roles |
| 문서 권한 필터 | 볼 권한이 없는 문서가 검색 결과에 나오면 안 될 때 | 검색 필터에 사용자 그룹 id | 추가 방법만 |
| 감사 로그 | 금융권 운영. 사후 점검에 필요한다 | 추가만 되는 테이블 또는 변경 불가 Blob 저장 | 구현 · audit.answer 로그 이벤트 |

- 감사 로그 필드: 사용자, 시각, 질문, 근거 문서 id, 모델, tool 호출, trace_id. 일반 로그와 저장소를 나눈다.


### 관측 · 알림

#### Logging (`logging`, 1차)

모든 모듈이 같은 함수로, 같은 모양의 로그를 남기게 한다. 환경에 따라 얼마나 자세히, 어떤 형식으로 남길지는 설정만 바꾼다.

포트: `get_logger(__name__) -> Logger`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 로거 팩토리 (기본) | 항상 쓴다. 로거는 여기서만 만든다 | structlog + 표준 logging 연동 | 구현 · wl/obs/log.py |
| 문맥 자동 주입 (기본) | 로그마다 trace_id · session_id · tenant 를 손으로 안 넣으려 할 때 | contextvars 에 묶어 두고 모든 로그에 자동 추가 | 구현 · contextvars + OTel trace_id |
| 환경별 프리셋 (기본) | dev · staging · prod 를 설정 한 줄로 전환 | config/{env}.yaml 의 logging 블록 | 구현 · config/{env}.yaml |
| 외부 라이브러리 로그 통일 | uvicorn · httpx · LangChain 로그가 따로 놀 때 | 같은 포맷터로 다시 연결, 시끄러운 로거는 WARNING 으로 | 구현 · ProcessorFormatter |
| 마스킹 처리기 | 로그에 개인정보가 남으면 안 되는 환경 | PII 모듈을 로그 처리 단계에 연결 | 구현 · mask_pii |
| ERROR 이상 알림 연결 | 에러 로그가 곧 알림이 되게 할 때 | 로그 핸들러 → 에러 알림 모듈 | 구현 · _to_alerts |

- print 금지. 문장 대신 이벤트 이름과 key=value 로 남겨야 나중에 검색 · 집계가 된다.

- 출력은 표준 출력(stdout) 한 곳으로만 보낸다. Container Apps 가 Log Analytics 로 모아 준다.

#### Trace 전파 (traceparent) (`traceparent`, 1차)

요청 하나가 여러 서버를 거칠 때, 모두 같은 요청이라는 걸 알려 주는 운송장 번호다. 에이전트가 받은 번호를 밖으로 나가는 모든 호출에 그대로 붙여야 한다. 한 곳이라도 빠지면 그 뒤 서버의 로그는 어느 사용자 요청이었는지 찾을 수 없다.

포트: `make_http_client() / inject(headers) / current_trace_id()`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 들어오는 요청에서 꺼내기 (기본) | 항상 쓴다 | opentelemetry-instrumentation-fastapi | 구현 · FastAPIInstrumentor |
| HTTP 클라이언트 자동 주입 (기본) | LLM · Decision · Embedding · 검색 · 사내 API 처럼 HTTP 로 나가는 모든 호출 | opentelemetry-instrumentation-httpx · requests · aiohttp | 구현 · make_http_client 요청 훅 |
| 공용 클라이언트 팩토리 (기본) | SDK 가 자기 클라이언트를 따로 만들어 주입이 빠질 때 | make_http_client() 를 SDK 의 http_client 인자로 전달 | 구현 · wl/obs/trace.py |
| MCP 전파 | MCP 서버 로그와 에이전트 로그를 이어야 할 때 | HTTP 방식은 헤더, stdio 방식은 요청 _meta 에 넣기 | 구현 · HTTP 헤더 + stdio _meta (ClientSession.call_tool 래퍼) |
| DB 전파 | 느린 쿼리가 어느 요청에서 나왔는지 찾을 때 | psycopg · SQLAlchemy 계측 | 구현 · psycopg 계측, SQL 주석에 traceparent |
| 큐 · 백그라운드 전파 | 요청을 큐에 넣고 다른 프로세스가 이어서 처리할 때 | 메시지 속성에 inject, 꺼낼 때 extract | 구현 · continue_trace(carrier) · 인덱서 activity |
| 스레드 전파 | 동기 함수를 스레드로 돌릴 때 | contextvars.copy_context().run | 추가 방법만 |
| 응답에 trace_id 돌려주기 | 사용자가 문의할 때 번호 하나로 로그를 찾게 하려 할 때 | 응답 헤더와 스트림 첫 이벤트에 포함 | 구현 · X-Trace-Id 헤더 · RUN_STARTED |
| 누락 검사 테스트 | 새 출구를 추가할 때마다 빠지지 않게 할 때 | 가짜 서버로 나가는 요청마다 traceparent 유무를 assert | 구현 · 로컬 테스트 (레포 미포함): LLM·임베딩·Decision·검색·Slack·Telegram·MCP HTTP/stdio·Postgres |

- asyncio.create_task 는 문맥을 복사해 주지만, 스레드 풀(run_in_executor)은 복사하지 않는다. 여기서 가장 많이 끊긴다.

- httpx.AsyncClient( 를 직접 만드는 코드를 CI 린트로 막는다. 팩토리를 거치지 않은 호출이 누락의 주된 원인이다.

- tenant · session 을 함께 넘기려면 baggage 를 쓰되 개인정보는 넣지 않는다. 외부 업체로 나가는 호출에는 baggage 를 뺀다.

#### Tracing · 메트릭 (`tracing`, 1차)

요청 하나가 어떤 노드 · 모델 · tool 을 거쳤고 각각 얼마나 걸렸는지 보는 화면이다. 수집은 OpenTelemetry 로 통일하고 보내는 곳만 바꾼다.

포트: `setup_tracing(cfg)`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| Langfuse (기본) | 폐쇄망에 직접 설치해야 하거나, 프롬프트 관리 · 평가까지 한곳에서 볼 때 | Langfuse 콜백 또는 OTel 수신 | 구현 · OTLP exporter 로 연결 |
| Azure Monitor (App Insights) | 인프라 팀 표준이 Azure 이고 다른 서비스와 한 화면에서 추적할 때 | azure-monitor-opentelemetry | 추가 방법만 |
| LangSmith | 외부 SaaS 사용이 허용되고 LangGraph 디버깅이 주목적일 때 | 환경 변수 설정 | 추가 방법만 |
| 메트릭 묶음 (기본) | 항상 쓴다 | 첫 토큰 지연, 전체 지연, 토큰 · 비용, tool 오류율, fallback 횟수, 피드백 | 구현 · run.finish 로그 (첫 토큰 · 전체 지연 · 토큰 · tool 오류) |

- 트레이스에 프롬프트 본문이 들어간다. 운영에서는 내보내기 전에 마스킹을 거치거나 본문 기록을 끈다.

#### 에러 알림 (`alert`, 1차)

에이전트 서버에서 에러가 나면 메신저로 바로 알린다. 어떤 메신저를 쓸지 정해지면 설정에 채널 한 줄만 추가하면 붙도록, 보내는 쪽을 하나의 모양으로 통일해 둔다.

포트: `Notifier.send(alert: Alert) -> None`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| Slack 웹훅 (기본) | 가장 빨리 붙일 때. 채널 하나에 고정 | Incoming Webhook URL 로 POST | 구현 · wl/obs/alerts.py SlackWebhook |
| Slack 봇 | 레벨별로 채널을 나누거나 같은 에러를 스레드로 묶을 때 | chat.postMessage | 추가 방법만 |
| Telegram 봇 | 소규모 팀 · 개인 휴대폰 푸시로 받을 때 | Bot API sendMessage | 구현 · TelegramBot |
| Teams 웹훅 | 고객사가 Microsoft 365 를 쓸 때 | Teams Workflows 웹훅 | 추가 방법만 |
| 메일 | 외부 메신저 반입이 안 되는 폐쇄망 | SMTP 또는 Azure Communication Services | 추가 방법만 |
| 범용 웹훅 | 사내 메신저 · 당직 호출 도구(PagerDuty 등)에 붙일 때 | URL + 본문 템플릿 설정 | 추가 방법만 |
| 콘솔 (보내지 않음) | dev 환경 · 테스트 | 로그로만 출력 | 구현 · ConsoleNotifier |
| 중복 억제 (기본) | 같은 에러가 연달아 날 때 채널이 도배되지 않게 | 같은 fingerprint 는 5분에 1번 + 발생 횟수 표시 | 구현 · AlertHub dedup |
| 레벨별 라우팅 | ERROR 는 채널에, CRITICAL 은 담당자 멘션으로 나눌 때 | 채널별 min_level 설정 | 구현 · 채널별 min_level |

- 알림이 실패해도 사용자 요청에는 영향을 주지 않는다. 비동기로 보내고 3초 타임아웃, 실패는 로그만 남긴다.

- 메시지는 마스킹을 거친 뒤 보낸다. 환경, 서비스, 에러 종류, trace_id, 트레이스 화면 링크를 꼭 넣는다.

- 거는 곳: API 전역 예외 처리기, 그래프 실행 래퍼, ERROR 이상 로그 핸들러, fallback 까지 모두 실패했을 때, 백그라운드 작업.

- 폐쇄망은 외부 메신저로 나가는 통신이 막혀 있을 수 있다. 프로젝트 초기에 아웃바운드 허용 여부부터 확인한다.

#### 평가 (`eval`, 2차)

프롬프트나 모델을 바꿨을 때 품질이 떨어지지 않았는지 숫자로 확인한다.

포트: `run_eval(dataset, agent) -> Report`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 골든셋 러너 (기본) | 항상 쓴다. 정답이 있는 질문 묶음으로 채점한다 | jsonl + pytest | 구현 · wl/eval.py |
| 판정 모델 채점 | 정답 문장이 하나로 정해지지 않는 답변 | 판정 모델은 설정에서 지정 | 구현 · llm.roles.judge |
| RAG 지표 | 검색이 문제인지 답변 생성이 문제인지 나눠 볼 때 | Ragas: faithfulness, context recall | 추가 방법만 |
| 경로 평가 | tool 을 올바른 순서로 불렀는지 볼 때 | 기대 tool 호출 순서와 비교 | 구현 · expect_tools |
| CI 회귀 게이트 | 점수가 기준 아래로 떨어지면 병합을 막을 때 | GitHub Actions 에서 골든셋 실행 | 추가 방법만 |


### 운영

#### 설정 조립 (`config`, 1차)

어떤 모듈을 어떤 부품으로 쓸지 한 파일에서 정한다. 환경(dev · staging · prod)에 따라 값만 덮어쓴다.

포트: `load_config(env) -> Settings / build_agent(settings)`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 계층 설정 (기본) | 항상 쓴다 | base.yaml ← {env}.yaml ← 환경 변수 순으로 덮어쓰기 (pydantic-settings) | 구현 · wl/config.py |
| 환경 선택 (기본) | 배포 대상에 따라 로그 · 알림 · 모델이 달라질 때 | APP_ENV=dev | staging | prod | 구현 · APP_ENV |
| 어댑터 레지스트리 | 설정의 문자열을 실제 클래스로 바꿀 때 | 이름 → 클래스 사전. 모든 모듈이 같은 방식 | 구현 · 모듈별 PROVIDERS 사전 |
| 비밀 값 | 키 · 접속 문자열을 파일에 두면 안 될 때 | Managed Identity(키 없음) + Container App secret. 회전 · 감사가 필요하면 private Key Vault 참조로 옮긴다 | 구현 · staging 은 ACA secret |
| 기능 플래그 | 일부 사용자에게만 새 기능을 켤 때 | 설정 값 또는 Azure App Configuration | 추가 방법만 |

- 시작할 때 설정을 검증해서, 빠진 값이 있으면 요청을 받기 전에 바로 실패하게 한다.

#### 캐시 · 속도 제한 · 큐 (`perf`, 3차)

비용과 지연을 줄이고, 몰리는 요청과 오래 걸리는 작업을 다룬다.

포트: `cache.get/set · limiter.acquire · queue.enqueue`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| 의미 캐시 | FAQ 처럼 비슷한 질문이 반복될 때. 개인별로 답이 달라지는 질문에는 쓰지 않는다 | Redis + Embedding 유사도 | 추가 방법만 |
| 정확 일치 캐시 | 개발 · 테스트 중 같은 호출을 반복할 때 | LLM 응답 캐시 | 추가 방법만 |
| 사용자별 속도 제한 | 한 사용자가 예산을 다 쓰지 못하게 할 때 | 토큰 버킷 (Redis) | 추가 방법만 |
| 작업 큐 | 문서 대량 수집 · 긴 리포트처럼 요청 시간 안에 못 끝내는 일 | Azure Service Bus 또는 arq | 추가 방법만 |
| 차단기 (circuit breaker) | 외부 시스템이 죽었을 때 계속 두드리지 않게 | 연속 실패 횟수 → 일정 시간 호출 중단 | 추가 방법만 |

#### 배포 (`deploy`, 2차)

같은 이미지를 환경만 바꿔 올린다.

포트: `Dockerfile + Terraform 모듈`

| 구현해 둘 것 | 이럴 때 쓴다 | 기술 | 이 레포 |
|---|---|---|---|
| Azure Container Apps (기본) | 대부분의 프로젝트 | 리비전 배포, 스케일 규칙 | 구현 · infra/staging (apply 대기) |
| AKS | 고객사 표준이 Kubernetes 일 때 | Helm 차트 | 추가 방법만 |
| 사설망 구성 | 데이터 · 모델은 VNet 안에 두고 화면만 공개할 때 | 단일 VNet + Private Endpoint + Entra 로그인(Easy Auth) | 구현 · infra/staging/network.tf |
| CI/CD (기본) | 항상 쓴다 | GitHub Actions + OIDC 로그인 (비밀 키 저장 없음) | 구현 · .github/workflows/deploy-staging.yml |
| 상태 확인 | 배포 직후 트래픽을 넘겨도 되는지 판단할 때 | /healthz (살아 있음), /readyz (모델 · DB 연결 확인) | 구현 · 0-트래픽 리비전 → /healthz → 승격 |


## Combinations by situation

프로젝트 조건이 정해지면 아래 한 줄을 출발점으로 잡는다.

| 상황 | 고르는 조합 | 알림 · 관측 |
|---|---|---|
| Azure 위에서 1~2주 데모 | ReAct · gpt-6-sol · wt-e5 · Azure AI Search 하이브리드 · SSE · Postgres 체크포인터 | Slack 웹훅 · App Insights · Langfuse |
| 금융 폐쇄망 POC | vLLM 서빙 모델 · wt-e5 임베딩 · pgvector 또는 Qdrant · 정규식 PII 마스킹 · 감사 로그 | 메일 또는 사내 메신저 웹훅 · Langfuse 셀프호스트 |
| 약관 · 규정 질의응답 | 고정 Workflow (검색 → 답변) · 조항 단위 청킹 · 출처 표기 · 근거 부족 시 거절 | 골든셋 회귀 테스트를 CI 게이트로 |
| 콜센터 상담 보조 | Router + Decision 모델로 의도 분류 · 짧은 지연이 우선이라 작은 모델 · WebSocket | 첫 토큰 지연(TTFT) 경보 |
| 여러 단계 업무 자동화 | Plan & Execute · 위험 tool 앞 HITL 승인 · 역할별 tool 권한 · 감사 로그 | CRITICAL 은 온콜 멘션 |
| tool 이 15개를 넘는 사내 포털 | 2단 tool 선택 (검색 → 판정) · MCP 클라이언트 · Supervisor 멀티 에이전트 | tool 오류율 대시보드 |

## Status

| 모듈 | 상태 | 비고 |
|---|---|---|
| 루프 패턴 | 구현 | ReAct · Plan&Execute · Router · Workflow · Reflexion · Supervisor. replan 은 생략 (계획 다시 세우기 없음) |
| LLM 게이트웨이 | 구현 | Foundry · OpenAI 호환 · 역할 매핑 · fallback · 구조화 출력 |
| Decision 모델 | 구현 | 전용 서버 · LLM 분류기 |
| Embedding 모델 | 구현 | wt-e5 서버 + OpenAI 호환 어댑터 |
| Tool selector | 구현 | 임베딩 top-k · always · 역할 필터 · MCP. 2단 선택은 추가 방법만 |
| State · Memory | 구현 | InMemory · Postgres 체크포인터, 장기 기억 store, trim |
| Prompt 관리 | 구현 | Jinja2 파일 + 도메인 덮어쓰기 |
| 문서 수집 | 구현 | PyMuPDF · 재귀 청킹 · Durable Functions 인덱서. staging 에서 예제 문서 28개 → 청크 3,953개 색인(약 5분 30초) |
| 검색 | 구현 | 로컬 하이브리드(BM25+벡터, RRF) · Azure AI Search(REST hybrid). 두 저장소 모두 순위는 RRF, 점수는 질문·청크 코사인 |
| 근거 · 정형 데이터 | 부분 | 출처 번호 · 근거 부족 시 거절. Text2SQL · 사내 API tool 은 추가 방법만 |
| Streaming | 구현 | AG-UI · SSE · 취소 · 재연결 · heartbeat |
| API 서버 · 인증 | 부분 | API 키 인증. Entra ID JWT 는 추가 방법만 |
| 사람 승인 (HITL) | 구현 | 위험 tool 승인 · 수정 · 거절 |
| 채팅 UI | 구현 | AG-UI 렌더러(토큰·단계·출처·확인한 정보·계획·승인 카드), 테마 토큰, 라이트 기본·다크·모바일, 재연결, 숨김 디버그 창 + Langfuse 따라가기 |
| 가드레일 | 구현 | 인젝션 정규식 · Decision 주제 라벨 · 금지 표현 |
| 개인정보 마스킹 | 구현 | 정규식 + Luhn, 되돌릴 수 있는 치환 · redact |
| 권한 · 감사 로그 | 부분 | 역할별 tool · 감사 로그 이벤트. 문서 ACL 필터는 추가 방법만 |
| Logging | 구현 | structlog · 환경 프리셋 · trace_id 자동 · ERROR → 알림 |
| Trace 전파 | 구현 | HTTP 출구 전부(공용 클라이언트) + DB(psycopg 주석) + MCP(HTTP 헤더 · stdio _meta) + 인덱서 activity carrier. 누락 검사는 로컬 테스트 |
| Tracing · 메트릭 | 구현 | OTel span (node · llm · tool) → OTLP → 자체 호스팅 Langfuse(staging). trace_id 가 traceparent 와 같아 알림의 trace_id 로 바로 찾는다 |
| 에러 알림 | 구현 | Slack 웹훅 · Telegram · 콘솔, 중복 억제, 레벨별 |
| 평가 | 구현 | golden.jsonl 러너(포함 문자열·tool 경로·출처·interrupt·판정 모델, 질문별 TTFT·지연·토큰) + 종료 코드 게이트. staging 은 `action=eval`(결과는 암호화 아티팩트). Ragas 는 추가 방법만 |
| 설정 조립 | 구현 | base ← env ← agent.yaml ← 환경 변수 |
| 캐시 · 속도 제한 · 큐 | 미구현 | 3차. 필요가 확인된 뒤에 붙인다 |
| 배포 | 구현 | staging 운영 중: 사설망(PE) · Entra 로그인 · 자체 호스팅 Langfuse · GitHub Actions(승인 없이 plan → 게이트 → preflight → apply → 0-트래픽 리비전 → 승격, 약 20분). prod 는 미구성 |

## Staging (Azure)

에이전트 웹과 Langfuse 화면 두 개만 인터넷에 열고, 나머지는 VNet 안에 둔다. 두 화면 모두 Entra 로그인을 거친다.

```
인터넷 → (Entra) → ca-wlagent-web-stg   에이전트 API + 채팅 UI
       → (Entra) → ca-wlagent-lf-stg    Caddy → Langfuse VM 10.60.4.10:3000

vnet-wlagent-stg 10.60.0.0/16
  snet-aca   Container Apps (web, embed, lf, job-wlagent-ops)      NAT 출구
  snet-pe    Private Endpoint: Foundry, AI Search, Storage blob/queue/table
  snet-pg    Postgres Flexible B1ms (public off)
  snet-vm    Langfuse v3 docker compose (공인 IP 없음)               NAT 출구
  snet-func  Durable 인덱서 (Flex Consumption, VNet 통합)            NAT 출구
```

- GitHub 러너는 Azure 제어면(리소스 생성 · 리비전 교체)만 부른다. DB 마이그레이션, Langfuse 확인처럼 VNet 안에서 해야 하는 일은 ACA Job `job-wlagent-ops`(`infra/ops.py`)가 한다.
- Key Vault 는 두지 않았다. Foundry · AI Search · Storage 는 Managed Identity 로 부르고, 남는 비밀(DB 비밀번호, Langfuse 키, Entra secret)은 Container App secret 과 VM cloud-init 으로 넣는다.
- 트레이스는 OTLP(`/api/public/otel`)로 Langfuse VM 에 바로 보낸다. 앱 코드는 바꾸지 않았고 `OTEL_EXPORTER=otlp` 와 인증 헤더 env 만 준다. traceparent 의 trace_id 가 Langfuse trace id 와 같다.
- AI Search 대신 Postgres pgvector 를 쓰려면 `KNOWLEDGE_STORE` 변수(Terraform `knowledge_store=pgvector`) 하나만 바꾼다. (pgvector 검색 어댑터는 아직 없다.)

### 처음 한 번 (순서대로)

1. RG Owner 계정으로 `az login` 한 뒤 bootstrap 을 돌린다. tfstate Storage(공유 키 off), CI 신원 `id-wlagent-github` + federated credential(`environment:staging`), Easy Auth 용 앱 등록 `wlagent-staging-auth`, GitHub secret/variable 을 만든다.
   ```bash
   infra/bootstrap.sh init <resource-group> WontaeKim89/quick_agent_poc
   ```
2. 브랜치에 push 하거나 Actions → deploy-staging → Run workflow(`deploy`). 승인 단계는 없다(아래 게이트가 대신한다).
   첫 apply 직전에 `infra/legacy-cleanup.sh` 가 첫 시도 때 만든 cae · 인덱서 VNet · 역할 할당을 지운다. 대상 중 하나라도 `azstack-project=wlagent` 태그가 아니면 아무것도 바꾸지 않고 멈춘다. (`--dry` 로 미리 볼 수 있다.)
3. Actions 요약에 나온 redirect URI 두 개를 앱 등록에 넣는다.
   ```bash
   infra/bootstrap.sh redirect https://ca-wlagent-web-stg.<domain>/.auth/login/aad/callback https://ca-wlagent-lf-stg.<domain>/.auth/login/aad/callback
   ```
4. 문서를 올리고 색인한다: `infra/upload-docs.sh <rg> <문서 폴더>` → `action=index`.
5. 골든셋과 E2E: `action=eval`. 결과 전체는 암호화 아티팩트로 남는다(키는 GitHub secret `EVAL_KEY`).
6. 화면 캡처: `action=capture`. 같은 앱 등록의 앱 토큰(Bearer)으로 Entra 를 통과하고, Langfuse 는 init 사용자로 로그인한 뒤 1440x900 라이트로 찍는다. PNG 는 암호화 아티팩트(보존 1일)로만 남고, 맥미니에서 `infra/fetch-capture.sh [run-id]` 가 `~/e2e-reports/quick_agent_poc/<시각>-staging-capture/` 로 받아 푼다.
   찍을 화면은 `ui/e2e/capture.ts` 가 정한다(없으면 첫 화면·문서 질문 응답·Langfuse trace 3장). 계약은 `infra/capture.mjs` 머리 주석: `export default async function capture(ctx: BrowserContext, env: {BASE_URL, LANGFUSE_URL, LANGFUSE_PROJECT, OUT_DIR, TRACE_ID})`, 인증·Langfuse 로그인이 끝난 context 를 받고 `ctx.newPage()` 만 쓴다.

인프라를 바꾸기 전에는 `AI_LOCATION=... CHAT_SKU=... infra/preflight.sh <rg>` 로 리전·SKU 가용성, 모델 쿼터, Policy 허용 SKU·리전, 예약된 이름을 먼저 본다(약 2분, 실패가 있으면 push 하지 않는다).

### 배포 흐름 (`.github/workflows/deploy-staging.yml`)

```
push → deploy job: legacy 정리(1회) → terraform plan(요약만 출력)
       → 게이트(infra/gate.py: wlagent 태그가 아닌 리소스의 변경·삭제가 1건이라도 있으면 중단)
       → preflight(CI 신원으로 읽을 수 있는 항목) → 바뀐 이미지만 az acr build → terraform apply
       → 인덱서 AzureWebJobsStorage 정리 + 호스트 Running 확인
       → web 0-트래픽 리비전 → /healthz → 100% 승격 → embed 교체 → 인덱서 코드 배포
       → ops job (마이그레이션, Langfuse 확인, trace_id 조회)
workflow_dispatch: deploy | index | eval | destroy | langfuse-admin | capture
```

- 누가 배포할 수 있나: CI 신원의 federated credential 은 `environment:staging` 만 받고, environment `staging` 은 이 브랜치만 허용한다. 트리거는 push 와 workflow_dispatch 뿐이라(pull_request 없음) 포크나 다른 브랜치는 Azure 에 로그인할 수 없다. 사람 승인은 없고, 다른 프로젝트 리소스를 건드리는 plan 은 게이트가 막는다.
- 레포가 public 이라 plan 은 리소스 주소와 동작(바뀌는 속성 이름까지)만 출력한다. 값은 로그에 남기지 않는다.
- 이미지 태그는 그 이미지 소스를 마지막으로 바꾼 커밋이다. ACR 에 이미 있으면 빌드하지 않고, 앱이 이미 그 이미지면 롤아웃도 건너뛴다. infra 만 바뀐 run 은 빌드 0회다.
- 문서 색인: 원본 문서는 레포에 없으므로 작업 PC 에서 `infra/upload-docs.sh <rg> <dir>` 로 올리고(Storage 공용 접근을 잠깐 열었다가 닫는다), `action=index` 로 Durable 인덱서를 한 번 돌린다.
- 임베딩 앱(embed)은 외부 ingress 에 IP 허용 목록(NAT IP, ACA 서브넷)을 건 형태다. internal ingress 로 바꾸지 않은 이유: 이 Container Apps 환경은 web·Langfuse 화면 때문에 외부(공용 LB) 환경이고, 외부 환경의 internal 앱은 같은 환경 안에서만 닿는다. VNet 통합된 Flex 인덱서는 환경 밖이라 private DNS zone 을 붙여도 공용 LB 로 가게 된다. 사설로만 열려면 embed 를 위한 internal 환경을 하나 더 두거나(서브넷 추가), 인덱서의 임베딩 단계를 ACA Job 으로 옮겨야 한다.
- 인덱서 함수의 `AzureWebJobsStorage`: azurerm 이 함수 설정을 바꿀 때마다 빈 AccountKey 연결 문자열로 다시 써 넣고, 이 값이 관리 ID 설정(`AzureWebJobsStorage__*`)을 가려 호스트가 멈춘다. 그래서 워크플로가 apply 뒤마다 지우고 호스트가 Running 인지 확인한다. 없애려면 함수 앱을 `azapi_resource`(Microsoft.Web/sites, functionAppConfig)로 옮겨 앱 설정을 직접 관리하면 된다.
- 골든셋·E2E: `action=eval` 이 ops job 안에서 두 도메인 골든셋을 gpt-6-sol 로 돌리고, 같은 이미지의 API 를 컨테이너 안 localhost 로 띄워 AG-UI 스트림 시나리오(문서 질문, tool 질문, HITL 승인, 취소, 정적 UI)를 확인한다. 답변은 색인 문서를 인용하므로 공개 로그에는 남기지 않는다.
- Langfuse 로그인: init 사용자 1명만 있고 가입은 막혀 있다. 비밀번호는 `az containerapp secret show -g <rg> -n ca-wlagent-lf-stg --secret-name langfuse-admin-password`.

### 한 번에 지우기

모든 리소스에 `azstack-project=wlagent` 태그가 붙어 있다.

```bash
# 1) 무엇이 있는지 본다
az resource list -g <rg> --query "[?tags.\"azstack-project\"=='wlagent'].{name:name,type:type}" -o table
# 2) Actions → deploy-staging → Run workflow → action=destroy (게이트 통과 후 바로 실행된다)
# 3) 남은 것(bootstrap 으로 만든 tfstate Storage, id-wlagent-github 등)은 태그 기준으로 지운다
az resource list -g <rg> --query "[?tags.\"azstack-project\"=='wlagent'].id" -o tsv | xargs -r az resource delete --ids
# 4) 앱 등록은 태그가 없어서 따로 지운다
az ad app delete --id $(az ad app list --display-name wlagent-staging-auth --query '[0].appId' -o tsv)
# 5) destroy 를 건너뛰고 태그로만 지웠다면, 다른 프로젝트 소유 privatelink.blob zone 에 남은 우리 A 레코드를 지운다
az network private-dns record-set a delete -g <rg> -z privatelink.blob.core.windows.net -n stwlagentstg7311 --yes
```

- 태그 삭제는 의존 관계 순서를 모른다. 한 번에 안 지워지면(서브넷 사용 중 등) 같은 명령을 다시 돌린다.
- RG 와 다른 프로젝트 리소스는 태그가 다르므로 위 명령에 걸리지 않는다. 실행 전에 1) 의 목록을 꼭 본다.

- Foundry 계정은 지워도 soft-delete 상태로 48시간 이름을 잡고 있다. 같은 이름을 바로 다시 쓰려면 purge 한다.
  ```bash
  az cognitiveservices account list-deleted --query "[?starts_with(name,'aif-wlagent')].{name:name,location:location}" -o table
  az cognitiveservices account purge -g <rg> -n aif-wlagent-swedencentral-7311 -l swedencentral
  az cognitiveservices account purge -g <rg> -n aif-wlagent-stg-7311 -l koreacentral   # 리전을 옮기기 전 계정
  ```
- 실패한 생성 시도가 남긴 이름(예: koreacentral 에서 실패한 Postgres)도 한동안 예약된다. 다시 만들 때 이름이 겹치면 리전이 들어간 이름을 쓴다.
- 지운 뒤 확인: 1) 의 목록이 비어 있고, `az network private-dns record-set a list -g <rg> -z privatelink.blob.core.windows.net` 에 `stwlagentstg7311` 이 없어야 한다.

## Migration from the previous skeleton

이 레포의 이전 코드(단일 노드 그래프 + 자체 SSE 형식 + CosmosDB 대화 저장)는 아래처럼 옮겼다.

| 이전 | 지금 |
|---|---|
| `config/settings.py` (env 별 .env / Key Vault 참조 확인) | `wl/config.py` 계층 설정 + `required_env` 로 시작 시 검증 |
| `api/core/logger.py` (색 콘솔, App Insights 핸들러) | `wl/obs/log.py` structlog 팩토리. App Insights 는 OTLP 로 |
| `agent/llm_endpoint.py` (예외 래퍼, 에러 문구를 LLM 으로 생성) | `wl/llm.py` 재시도 · fallback. 사용자 문구는 고정 문구로 (에러 중에 LLM 을 또 부르지 않음) |
| `api/routers/chat.py` (자체 SSE 이벤트, 큐 2개) | `wl/streaming.py` AG-UI + RunHub |
| CosmosDB 대화 이력 · Redis 세션 재연결 | LangGraph 체크포인터 (Postgres) + RunHub. CosmosDB 체크포인터 · Redis 스트림은 추가 방법만 |
| assistant-ui Next.js 화면 | `ui/` AG-UI 이벤트 렌더러 |
