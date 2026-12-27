# 🎸 Automatic Bass Transcription & Separation Pipeline

![Python](https://img.shields.io/badge/Python-3.10-blue.svg)
![PyTorch](https://img.shields.io/badge/PyTorch-AI-orange.svg)
![FastAPI](https://img.shields.io/badge/FastAPI-API-green.svg)
![Celery](https://img.shields.io/badge/Celery-Distributed_Queue-37814A.svg)
![Redis](https://img.shields.io/badge/Redis-Broker-DC382D.svg)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-DB-blue.svg)
![Docker](https://img.shields.io/badge/Docker-Ready-blue.svg)

## 📌 Project Overview
본 프로젝트는 믹스된 오디오 음원에서 베이스 트랙을 분리하고, 이를 바탕으로 **실제 연주 가능한 타브 악보(ASCII Tablature)와 물리적 MIDI 파일**을 자동 생성하는 End-to-End AI 파이프라인입니다.

단순한 주파수 추출을 넘어, 베이시스트의 생체역학적 운지 제약(String Skipping, Fret Shift, Open String Flight-time)을 수학적으로 모델링한 **Viterbi HMM 알고리즘**으로 최적 운지법(Smart Fingering)을 탐색합니다. 백엔드 인프라는 **FastAPI + Celery + Redis + PostgreSQL** 기반의 비동기 분산 작업 큐로 구성되어, API 게이트웨이와 무거운 GPU/CPU 추론 워커를 물리적으로 격리해 서비스 생존성(Survivability)과 작업 상태 영속성을 보장합니다.

## ✨ Key Features
1. **High-Fidelity Bass Separation:** `Demucs` (`htdemucs` 4-Stem) 모델로 베이스 트랙을 분리하고, `float32` In-place 합산 및 중간 스템 즉시 삭제 로직으로 메모리·디스크 피크를 억제하며 Bassless MR(Backing Track)을 생성합니다.
2. **Robust Pitch Tracking:** `torchcrepe` CNN 모델 기반 피치 추적(30초 단위 Chunking, OOM 시 동적 배치 백오프, Onset 기반 파티션 옥타브 보정 적용).
3. **Viterbi Smart Fingering (HMM):** 동적 계획법(DP)을 통해 3-Tier 물리 이동 비용, 비대칭 시간 가중치, 하이 프렛 페널티를 계산하여 전역 최적 운지 경로를 디코딩합니다. (유효 음역 기준 4현/5현 동적 전환 지원)
4. **Rhythmic Quantization & Dual Rendering:** Bassless MR 기반 전역 템포 맵(BPM) 추출 및 SSE(오차 제곱합) 기반 3연음/16분음표 Soft Quantization을 적용하며, 시각용 타브(Quantized)와 청각용 MIDI(Unquantized)를 분리 렌더링합니다.
5. **Distributed Async Serving & SQL SSOT:** FastAPI(Thin Gateway)와 Celery 추론 워커(`--pool=solo`)를 Redis 브로커로 분리하고, PostgreSQL + SQLAlchemy 2.0(`asyncpg`)을 상태·메타데이터의 단일 진실 공급원(SSOT)으로 유지합니다. (`API: QueuePool` / `Worker: NullPool` 동적 분기 및 단명 세션 적용)
6. **Fault-Tolerant Resource Management:** Task 단위 샌드박스 격리, Celery `@worker_ready.connect` 기반 고아 태스크 자가 치유(Self-healing), Redis 브로커 장애 시 503 롤백, Queue-Aware TTL 지연 클린업(`worker.cleanup_sandbox`) 및 FastAPI Lifespan GC를 제공합니다.

---

## 🚀 Quick Start (설치 및 실행)

본 프로젝트는 오디오 처리 시스템 라이브러리(`ffmpeg`, `libsndfile1`), PostgreSQL, Redis 환경이 요구됩니다. 배포 편의성을 위한 **Docker Compose 환경**과 8GB RAM 로컬 개발 환경에 맞춘 **WSL2 네이티브 구동 방식(ADR-018)**을 모두 지원합니다.

### 0. 저장소 클론 및 환경 변수 준비
```bash
git clone [https://github.com/sjkim-audio/Bass-separator.git](https://github.com/sjkim-audio/Bass-separator.git)
cd Bass-separator

# 로컬 네이티브 실행 시 환경 변수 템플릿 복사 후 로컬 DB/브로커 설정 기입
cp .env.example .env
```

### 1. 전체 스택 구동 (Docker Compose — 권장 배포 방식)
PostgreSQL, Redis, FastAPI 서버, Celery 추론 워커(`--pool=solo`) 컨테이너를 일괄 빌드 및 기동합니다. (`docker-compose.yml`에 정의된 컨테이너 기본 환경변수를 사용하며, API 컨테이너 기동 시 `alembic upgrade head` 마이그레이션이 자동 실행됩니다.)
```bash
docker-compose up -d --build
```
* **API Swagger UI:** `http://localhost:8000/docs`
* **API 상세 명세:** [`docs/API_SPEC.md`](./docs/API_SPEC.md)

### 2. 로컬 네이티브 구동 (WSL2 / Linux 개발 환경)
사전에 PostgreSQL, Redis 서비스와 시스템 패키지(`ffmpeg`, `libsndfile1`)가 설치 및 실행되어 있어야 합니다.
```bash
# Python 3.10 가상환경 구성 및 의존성 설치
pip install -r requirements.txt

# 1) DB 스키마 마이그레이션 적용
alembic upgrade head

# 2) 터미널 1: FastAPI API 서버 실행
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

# 3) 터미널 2: Celery 분산 추론 워커 실행 (CUDA 안전성을 위해 --pool=solo 필수)
IS_CELERY_WORKER=true celery -A app.worker.celery_app worker --loglevel=info --pool=solo
```

### 3. Web UI 구동 (Streamlit)
백엔드 API(`http://localhost:8000`)가 실행 중인 상태에서 프론트엔드 대시보드를 띄워 오디오 재생, 타브 악보 확인, MIDI 다운로드를 테스트합니다.
```bash
streamlit run app.py
```
* **웹 데모 접속:** `http://localhost:8501`

### 4. 단독 CLI 실행 (API·DB 없이 코어 파이프라인만 실행)
```bash
# 프로젝트 루트에서 모듈 형식으로 실행
python -m src.main -i path/to/audio.wav

# 이미 분리된 단일 베이스 트랙(DI)인 경우 Demucs 생략
python -m src.main -i path/to/bass_only.wav --skip_separation
```

---

## 📊 Benchmark Evaluation (성능 평가)

알고리즘 고도화 및 모델 교체 시 성능 회귀(Regression)를 검증하기 위한 정량 평가 CLI 프레임워크입니다. (`Slakh2100-redux` 클린 테스트셋 130곡 기준)

```bash
# 1. Colab / 로컬 환경 필수 의존성 점검
python -c "from src.env_setup import init_colab_env; init_colab_env()"

# 2. 대규모 배치 평가 가동 (task: isolated | e2e | sep)
python -m src.evaluation.run_batch_eval \
    --test_dir ./slakh_processed/test \
    --task e2e \
    --onset_tolerance 0.1 \
    --exp_id Phase8_Baseline

# 3. 단일 트랙 소스 분리 평가 (선택 인자 --mix 제공 시 2채널 SIR 정상 산출)
python -m src.evaluation.run_eval \
    --mode sep \
    --ref path/to/bass_gt.wav \
    --est path/to/est_bass.wav \
    --mix path/to/mix.wav
```
*평가 결과는 `results/` 디렉토리 내 JSON 파일로 트랙 단위로 실시간 누적 저장됩니다.*

---

## 🧠 Core Pipeline Architecture (데이터 흐름도)

비동기 분산 큐(Celery + Redis)와 PostgreSQL 상태 영속화가 결합된 E2E 파이프라인 흐름입니다.

1. **Task Request & Enqueue (FastAPI):** 클라이언트가 오디오 파일 업로드 → 파일 크기 검증(최대 50MB) 및 파일명 정제 → PostgreSQL에 `PENDING` 레코드 기록 → Redis 브로커로 Celery 태스크 발행(`.delay()`) 후 `202 Accepted` 즉시 반환 *(브로커 장애 시 임시 파일 삭제, DB `FAILED` 롤백 및 `503` 반환)*.
2. **Worker Consumption & Separation (Celery `--pool=solo`):** 독립 프로세스 워커가 작업을 소비해 단명 세션으로 상태를 `PROCESSING`으로 갱신 → 태스크 전용 절대 경로 샌드박스(`outputs/{task_id}/`)에서 `Demucs` 4-Stem 분리(`timeout=600`) 및 `float32` In-place MR 병합 후 중간 스템 3종 즉시 삭제.
3. **Pitch Tracking:** `CREPE` (`tiny`) 모델 추론(30초 Chunking, `fmin=40Hz ~ fmax=500Hz`, OOM 동적 배치 백오프) 및 신뢰도 기반 Onset 파티션 옥타브 보정 수행.
4. **Parsing & Symbolic Culling:** 상태 머신 디바운싱·Wobble 버퍼로 이산 노트 추출 → 플럭(Pluck) 노이즈 기호 영역 병합 → 유효 Low B 음역 기반 4현/5현 자동 판별.
5. **Smart Fingering:** `Viterbi HMM` 디코더로 생체역학적 최적 운지 경로(`string_idx`, `fret`) 전역 탐색.
6. **Rhythmic Quantization:** Bassless MR 기준 글로벌 템포 맵(BPM) 추출 → 오차 제곱합(SSE) 기반 3연음/16분음표 Soft Quantization 및 단선율 강제화.
7. **Dual Rendering & Persistence:** Quantized ASCII 타브와 Unquantized 물리적 MIDI(`.mid`)를 분리 생성 → PostgreSQL에 `SUCCESS` 상태 및 `TranscriptionResponse`(JSONB) 영구 저장 *(예외 시 `FAILED` 및 `error_log` 기록)*.
8. **Self-healing & Cleanup:** 추론 종료 직후 `worker.cleanup_sandbox` 지연 태스크(1시간 Queue-Aware TTL)를 예약하고, 워커 재기동 시 `@worker_ready.connect`가 고아 `PROCESSING` 태스크를 `FAILED`로 정산하며 FastAPI Lifespan GC가 만료 샌드박스를 정리합니다.

---

## 📂 Repository Structure

```text
.
├── alembic/              # 데이터베이스 마이그레이션 스크립트 (Alembic)
│   └── versions/         # 스키마 리비전 히스토리
├── app/                  # FastAPI 비동기 REST API 서버 및 분산 워커 계층
│   ├── database/         # DB 연결, 세션 관리 및 SQLAlchemy ORM 모델
│   │   ├── core.py       # API(QueuePool)와 워커(NullPool) 실행 주체별 커넥션 풀 동적 분기 엔진
│   │   └── models.py     # 비동기 작업 상태(FSM) 및 메타데이터(JSONB) 영속성 ORM 모델
│   ├── schemas/          # API 응답 및 데이터 컨트랙트 계층 (Pydantic DTO)
│   ├── main.py           # API 라우팅, 작업 큐 위임(.delay)·503 롤백, Lifespan 샌드박스 GC 및 상태 조회
│   └── worker.py         # Redis 브로커 기반 Celery 분산 추론 워커, @worker_ready 자가 치유 및 TTL 클린업 태스크
├── docs/                 # 프로젝트 기술 문서 (표준 Taxonomy 적용)
│   ├── ADR/              # Architecture Decision Records (설계 의사결정 기록)
│   ├── devlogs/          # 알고리즘 실험 및 인프라 트러블슈팅 일지
│   ├── planning/         # 향후 로드맵, 파인튜닝 계획 및 전략적 트레이드오프
│   └── API_SPEC.md       # 프론트엔드-백엔드 비동기 통신 규약
├── notebooks/            # EDA, 알고리즘 프로토타이핑 및 R&D 연구 환경
├── src/                  # 코어 비즈니스 로직 및 DSP 라이브러리 (도메인 분리)
│   ├── core/             # 파이프라인 제어 및 외부 연산 격리
│   │   ├── demucs_runner.py  # Demucs 4-Stem 분리 래퍼, timeout 제어 및 float32 In-place MR 병합 로직
│   │   └── pipeline.py       # 분리 -> 트래킹 -> 파싱 -> 디코딩 -> 양자화로 이어지는 상태 제어 중앙 컨트롤러
│   ├── evaluation/       # 벤치마크 및 다중 도메인 성능 정량 평가 프레임워크
│   │   ├── evaluator.py      # mir_eval(BSS/채보) 정량 지표 채점 및 위상 지연 동기화(Alignment) 코어
│   │   ├── run_batch_eval.py # 대규모 데이터셋(Slakh2100) 비동기 배치 평가 및 OOM/메모리 누수 방어 스크립트
│   │   ├── run_eval.py       # 단일/다중 도메인 평가 수행용 CLI 엔트리포인트
│   │   └── visualization.py  # 멜 스펙트로그램, 피아노 롤, 오차 스캐터 플롯 등 평가 지표 시각화 도구
│   ├── models/           # 데이터 스키마 및 도메인 객체
│   │   └── events.py         # 파이프라인 전반을 관통하는 단일 진실 공급원(SSOT) 불변(Immutable) 객체 모델
│   ├── renderers/        # 최종 결과물 포맷팅 및 직렬화 로직
│   │   ├── midi_renderer.py  # 양자화(Grid Snap)를 배제하여 실제 연주의 그루브(Micro-timing)를 보존하는 .mid 추출기
│   │   └── tab_renderer.py   # 양자화된 격자 데이터 기반으로 겹침 없는 단선율 ASCII 텍스트 악보 생성기
│   ├── transcription/    # 음향 분석 및 타브 악보 변환 핵심 알고리즘
│   │   ├── fingering.py      # Viterbi HMM 동적 계획법(DP)을 활용한 생체역학적(수평/수직, 개방현) 최적 운지법 디코더
│   │   ├── parser.py         # 오디오 신호 배열을 이산적 이벤트로 파싱 및 플럭(Pluck) 노이즈 병합(Symbolic Culling) 처리
│   │   ├── quantization.py   # MR 트랙 기준 템포(BPM) 추출 및 오차 제곱합(SSE) 동적 격자 스냅/단선율화 엔진
│   │   └── tracker.py        # CREPE 딥러닝 기반 피치 추적 및 Onset 기반 파티션 필터링(옥타브 도약 방어) 로직
│   ├── augmentation.py       # 파인튜닝을 대비한 Pedalboard 기반 아날로그 질감(Distortion/Compressor) 데이터 증강 모듈
│   ├── env_setup.py          # 구글 코랩 및 로컬 환경의 OS 종속성(FFmpeg 등) 자동 구축 헬퍼 스크립트
│   ├── main.py               # 백엔드 API 없이 단일 터미널 환경에서 코어 파이프라인을 실행하는 CLI 래퍼
│   └── utils.py              # 구글 드라이브 연동, 평가 결과 JSON I/O 등 공통 유틸리티 함수 모음
├── .dockerignore         # Docker 빌드 컨텍스트 제외 규칙 (시크릿·노트북·산출물 차단)
├── .env.example          # 로컬 및 컨테이너 환경변수 구성 템플릿 (DB URL, Redis Broker 등)
├── alembic.ini           # Alembic 설정 파일
├── app.py                # Streamlit 기반 프론트엔드 웹 데모 (MVP 시각화 및 다운로드)
├── docker-compose.yml    # API 서버, Celery 워커, PostgreSQL, Redis 컨테이너 오케스트레이션
├── Dockerfile            # API 서버 및 추론 워커 이미지 빌드 명세서
├── requirements.txt      # Python 패키지 의존성
├── LICENSE               # 오픈소스 라이선스
└── README.md             # 프로젝트 개요 및 가이드 (현재 파일)
```
