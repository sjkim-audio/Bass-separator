# [ADR-019] API 생존성 확보를 위한 Celery + Redis 기반 분산 작업 큐 및 추론 워커 격리

* **Status:** Accepted
* **Date:** 2026-12-14
* **Category:** Backend-Infra / Distributed Architecture
* **Related Documents:** [Celery_Integration_devlog.md](../devlogs/Celery_Integration_devlog.md), [Backend_devlog.md](../devlogs/Backend_devlog.md), [016-queue-aware-ttl-and-lifespan-gc.md](./016-queue-aware-ttl-and-lifespan-gc.md), [017-short-lived-session-and-computation-isolation.md](./017-short-lived-session-and-computation-isolation.md)

## 1. Context (배경)

Phase 9-1(ADR-017)에서 PostgreSQL과 `SQLAlchemy 2.0 (asyncpg)`을 도입해 작업 상태 영속화와 단명 세션(Short-lived Session) 격리를 달성했으나, 추론 연산은 여전히 FastAPI 단일 프로세스 내부의 `BackgroundTasks`와 `asyncio.Semaphore(1)`에 의존하는 모놀리식 구조로 남아 있었다.

이로 인해 프로덕션 서빙 관점에서 다음과 같은 구조적 결함이 지속되었다.
1. **단일 장애점 (SPOF):** 대용량 오디오 추론 중 GPU VRAM OOM이나 C++ 오디오 백엔드 크래시(SIGSEGV)가 발생하면 추론 작업만 실패하는 것이 아니라 **FastAPI(Uvicorn) 웹 서버 프로세스 전체가 동반 종료**되어, 다른 사용자의 요청 접수 및 상태 폴링까지 전면 마비된다.
2. **프로세스 종속적 동시성 제어:** `asyncio.Semaphore(1)`는 단일 프로세스 메모리 내에서만 유효하므로, API 서버 멀티 워커 확장이나 추론 노드 분리(Scale-out) 시 동시성 제어가 무력화된다.
3. **수명주기 결합 문제:** API 서버 재시작과 추론 워커 실행이 분리되지 않아, 무중단 재배포나 장애 격리가 불가능하다.

## 2. Decision (결정)

웹 요청 처리(I/O Bound)와 딥러닝 추론(GPU/CPU Bound)을 별도의 OS 프로세스(및 컨테이너)로 물리적으로 분리하기 위해 **Redis(Message Broker) + Celery Worker** 기반의 분산 작업 큐 아키텍처를 채택하며, 기존 영속성 및 리소스 관리 원칙과 충돌하지 않도록 다음 세부 규약을 강제한다.

1. **PostgreSQL 단일 진실 공급원(SSOT) 유지 (`task_ignore_result=True`):**
   * Redis는 순수 메시지 브로커로만 사용하고 Celery의 `result_backend`를 비활성화한다.
   * 작업 상태(`PENDING`, `PROCESSING`, `SUCCESS`, `FAILED`)와 대용량 분석 결과(`TranscriptionResponse` JSONB)는 PostgreSQL이 단독으로 영속화한다.
2. **CUDA 안전 단일 순차 워커 풀 (`--pool=solo`):**
   * Celery 기본 `prefork` 풀의 `fork()` 시스템 콜이 유발하는 PyTorch CUDA 컨텍스트 초기화 충돌을 차단하고 단일 GPU 추론을 직렬화하기 위해, 워커 실행 모드를 `--pool=solo`, `worker_prefetch_multiplier=1`, `task_acks_late=True`로 고정한다.
3. **실행 주체별 DB 커넥션 풀 동적 이원화 (`QueuePool` vs `NullPool`):**
   * 상시 이벤트 루프를 유지하는 FastAPI 서버는 `AsyncAdaptedQueuePool`(`pool_size=5`, `pool_pre_ping=True`)을 유지한다.
   * 태스크마다 `asyncio.run()`으로 이벤트 루프를 생성·폐쇄하는 Celery 워커(`IS_CELERY_WORKER=true` 또는 `celery` CLI 엔트리포인트 감지)에서는 `NullPool`을 강제하고, 코루틴 종료(`finally`) 시 `await engine.dispose()`를 호출해 `asyncpg`의 이벤트 루프 교차 바인딩 충돌을 원천 차단한다.
4. **워커 주도 자가 치유(Self-healing) 및 브로커 장애 방어:**
   * 고아 태스크(`PROCESSING` $\rightarrow$ `FAILED`) DB 정산 책임을 FastAPI `lifespan`에서 `app/worker.py`의 `@worker_ready.connect` 시그널로 이관하여, API 서버 재시작(`--reload`) 시 정상 추론 중인 작업이 강제 실패 처리되는 레이스 컨디션을 제거한다.
   * `task_acks_late=True` 환경에서 OOM 크래시 후 재전달된 메시지가 무한 재실행(Poison Pill 루프)되지 않도록, 워커 진입 시 DB 상태가 `PENDING`이 아닌 태스크는 즉시 스킵한다.
   * `POST /api/v1/transcribe`의 `.delay()` 발행을 `try-except`로 감싸 Redis 장애 시 임시 업로드 파일을 삭제하고 DB 레코드를 `FAILED`로 롤백한 뒤 `HTTP 503`을 반환한다.
5. **지연 태스크 기반 Queue-Aware TTL 및 공유 스토리지 경로 통일:**
   * `asyncio.run()` 종료 시 증발하는 인메모리 코루틴 타이머를 대체하기 위해 독립 지연 태스크(`worker.cleanup_sandbox`, `apply_async(countdown=3600)`)를 도입한다.
   * API 서버와 워커 간 파일 경로 불일치(404)를 막기 위해 `PROJECT_ROOT` 기준 절대 경로(`RESULT_DIR`)로 통일하고, Docker 환경에서는 `temp_uploads` 및 `outputs` 공유 볼륨을 마운트한다.

## 3. Considered Options (검토된 대안들)

1. **FastAPI `BackgroundTasks` + `asyncio.Semaphore(1)` 유지:** 추가 인프라 없이 단순하나, GPU OOM 시 API 서버 전체가 다운되는 SPOF 결함을 해결할 수 없어 기각했다.
2. **경량 Python 비동기 큐(`ARQ` / `RQ`):** 구현이 단순하나, 워커 기동 시그널 훅(`@worker_ready.connect`), 지연 실행 스케줄링(`countdown`), `acks_late` 기반 전달 보장 및 운영 모니터링 생태계 측면에서 Celery 대비 확장성이 제한적이어서 기각했다.
3. **Celery + Redis(Broker-only) + PostgreSQL SSOT:** 프로세스 완전 격리, CUDA 안전 실행 제어(`--pool=solo`), 기존 SQLAlchemy SSOT 및 Queue-Aware TTL 모델과의 높은 정합성을 동시에 충족하므로 최종 채택했다.

## 4. Rationale (의사결정 근거)

### 4.1. 장애 격리 및 API 게이트웨이 생존성
FastAPI를 파일 검증, DB `PENDING` 기록, 메시지 발행만 담당하는 Thin API Gateway로 축소함으로써, 추론 워커가 OOM으로 강제 종료되더라도 API 서버는 영향을 받지 않고 정상 응답(`GET /tasks/{task_id}`, `503` 등)을 유지할 수 있다.

### 4.2. 이중 상태 저장(Dual-State Drift) 방지
Celery `result_backend`를 활성화하면 Redis와 PostgreSQL 양쪽에 상태와 대용량 악보 JSON이 중복 저장되어 메모리 낭비와 상태 불일치가 발생한다. Redis를 순수 브로커로 한정함으로써 인메모리 점유를 최소화하고 PostgreSQL 중심의 단일 상태 머신(FSM)을 유지했다.

### 4.3. 비동기 드라이버(`asyncpg`)와 동기 워커 간 런타임 정합성
동기식 Celery 태스크에서 코어 비동기 코드를 재사용하기 위해 `asyncio.run()`을 반복 호출하면, 커넥션 풀에 남은 `asyncpg` 소켓이 이미 닫힌 이전 이벤트 루프를 참조해 `RuntimeError`가 발생한다. `NullPool` 분기와 `engine.dispose()`는 회당 2~5ms의 TCP 연결 비용을 감수하는 대신 수십 초 단위의 추론 파이프라인에서 이벤트 루프 크래시를 100% 차단하는 실용적 절충안이다.

### 4.4. 상태 복구 책임의 소유권 일치
`PROCESSING` 상태는 API 서버가 아니라 추론 워커가 소유하는 실행 상태다. 따라서 고아 태스크 정산 시점을 FastAPI 부팅(`lifespan`)이 아닌 Celery 워커 기동(`@worker_ready.connect`)에 바인딩해야 API 재배포와 워커 장애 복구 간의 레이스 컨디션이 해소된다.

## 5. Consequences (결과)

* **Positive:**
  * GPU 추론 장애(OOM 등)로부터 FastAPI 웹 서버가 물리적으로 격리되어 시스템 생존성이 확보되었다.
  * 프로세스 분리 이후에도 ADR-016(Queue-Aware TTL)과 ADR-017(Short-lived Session 및 코어 파이프라인 DB 무관성)의 설계 원칙이 온전히 보존되었다.
  * 브로커 장애 시 503 롤백과 재전달 스킵 가드를 통해 고아 레코드, 임시 파일 누수, Poison Pill 무한 재시도 리스크를 차단했다.
* **Negative & Limitations:**
  * **운영 복잡도 증가:** API 서버 외에 Redis 브로커와 Celery 워커 프로세스, 그리고 두 프로세스 간 공유 디렉토리(`app/temp_uploads`, `outputs`)의 정합성을 함께 관리해야 한다.
  * **단일 워커 전제의 Self-healing 한계:** 현재 `@worker_ready.connect`는 단일 GPU 워커(`--pool=solo`) 환경을 전제로 DB 내 모든 `PROCESSING` 레코드를 일괄 `FAILED`로 정산한다. 향후 다중 워커 노드로 수평 확장(Scale-out)할 경우, 타 워커가 정상 처리 중인 작업을 오판하지 않도록 `worker_id` 바인딩 또는 Heartbeat 기반 타임아웃 정산으로 고도화해야 한다.
  * **지연 태스크의 브로커 메모리 점유:** `cleanup_sandbox_task.apply_async(countdown=3600)` 메시지는 1시간 동안 Redis/워커 메모리에 대기한다. 트래픽 규모가 커질 경우 주기적 스케줄러(Celery Beat) 기반의 배치 클린업으로 전환할 필요가 있다.
  * **브로커 재연결 지연:** Redis 완전 다운 시 Kombu 기본 재연결 정책에 따라 `POST /transcribe`가 `503`을 반환하기까지 수 초의 대기가 발생할 수 있다.
