# 🎸 Bass Transcription API Specification (v1)

본 API는 대용량 오디오 딥러닝 추론에 최적화된 **비동기 작업 큐 및 폴링(Asynchronous Polling)** 아키텍처를 사용합니다. FastAPI가 요청을 수락해 PostgreSQL에 작업 상태를 영속화하고 Redis/Celery 워커로 추론을 위임하며, 클라이언트는 반환받은 `task_id`를 이용해 처리 완료 여부를 주기적으로 조회합니다.

* **Base URL:** `/api/v1`
* **Workflow:** `POST /transcribe` (업로드 및 큐 등록) -> `202 Accepted` (`PENDING`) -> `GET /tasks/{task_id}` (2~3초 주기 폴링) -> `SUCCESS` 수신 후 `/downloads/{task_id}/{filename}`에서 오디오/MIDI 다운로드

---

## 1. 전사 작업 요청 (Upload & Enqueue Task)

오디오 파일을 서버에 업로드하고 PostgreSQL에 `PENDING` 레코드를 생성한 뒤, Celery 분산 워커(Redis 브로커)로 베이스 분리 및 타브 채보 파이프라인을 위임합니다.

* **URL:** `/transcribe`
* **Method:** `POST`
* **Content-Type:** `multipart/form-data`

### Request Parameters
| Name | Type | In | Required | Description |
| :--- | :--- | :--- | :---: | :--- |
| `file` | file | formData | **Yes** | 분석할 오디오 파일 (`.wav`, `.mp3` 등). **최대 50MB 제한.** |

### Responses

**✅ 202 Accepted (작업 큐 등록 완료)**
DB에 작업이 생성되었으며, Celery 브로커(Redis) 대기열에 정상 등록되었음을 의미합니다.
```json
{
  "status": "PENDING",
  "task_id": "550e8400-e29b-41d4-a716-446655440000",
  "message": "Inference successfully enqueued to Celery worker."
}
```

**❌ 413 Payload Too Large**
업로드 파일 크기가 50MB를 초과했을 때 발생합니다.
```json
{
  "detail": "File too large (Max 50MB)"
}
```

**❌ 503 Service Unavailable**
Redis 브로커 장애 등으로 인해 Celery 작업 큐 발행에 실패했을 때 발생합니다. (서버 내부에서 임시 업로드 파일을 즉시 삭제하고 DB 레코드를 `FAILED`로 롤백합니다.)
```json
{
  "detail": "Task queue broker is temporarily unavailable. Please try again later."
}
```

---

## 2. 작업 상태 및 결과 조회 (Poll Task Status)

발급받은 `task_id`를 사용하여 PostgreSQL에 기록된 작업 상태를 조회하고, 완료 시 전체 악보 데이터 및 다운로드 URL을 수신합니다. (권장 폴링 주기: 2~3초)

* **URL:** `/tasks/{task_id}`
* **Method:** `GET`

### Request Parameters
| Name | Type | In | Required | Description |
| :--- | :--- | :--- | :---: | :--- |
| `task_id` | string | path | **Yes** | `/transcribe`에서 반환받은 UUID |

### Task Lifecycle (FSM)
`PENDING` (큐 대기) -> `PROCESSING` (워커 추론 중) -> `SUCCESS` (완료) | `FAILED` (실패 또는 워커 비정상 종료 후 정산)

### Responses

**🕒 200 OK (대기 중 — `PENDING`)**
작업이 Redis 큐에 등록되어 Celery 워커의 처리를 기다리는 상태입니다.
```json
{
  "status": "PENDING",
  "task_id": "550e8400-e29b-41d4-a716-446655440000"
}
```

**⏳ 200 OK (추론 진행 중 — `PROCESSING`)**
Celery 워커가 Demucs 음원 분리 및 CREPE 채보 파이프라인을 실행 중인 상태입니다. 클라이언트는 폴링을 계속 유지해야 합니다.
```json
{
  "status": "PROCESSING",
  "task_id": "550e8400-e29b-41d4-a716-446655440000"
}
```

**✅ 200 OK (작업 완료 및 결과 반환 — `SUCCESS`)**
`TranscriptionResponse` 구조체가 반환됩니다. `events` 배열의 부동소수점 필드(`start_time`, `duration`, `confidence`)는 페이로드 최적화를 위해 **소수점 3자리(밀리초 해상도)**로 반올림되어 전송됩니다.
```json
{
  "status": "SUCCESS",
  "task_id": "550e8400-e29b-41d4-a716-446655440000",
  "bpm": 125.0,
  "ascii_tab": "🎸 Quantized Bass Tab (BPM: 125)\n...",
  "metadata": {
    "task_id": "550e8400-e29b-41d4-a716-446655440000",
    "model_version": "demucs-htdemucs-v4.1_crepe-tiny",
    "processing_time_ms": 14520.35,
    "bass_audio_url": "/api/v1/downloads/550e8400-e29b-41d4-a716-446655440000/bass.wav",
    "bassless_audio_url": "/api/v1/downloads/550e8400-e29b-41d4-a716-446655440000/bassless_backing.wav",
    "midi_url": "/api/v1/downloads/550e8400-e29b-41d4-a716-446655440000/550e8400-e29b-41d4-a716-446655440000.mid"
  },
  "events": [
    {
      "start_time": 0.08,
      "duration": 0.96,
      "midi_note": 38,
      "string_idx": 3,
      "fret": 0,
      "confidence": 0.985
    }
  ]
}
```
> **Note (무음/미검출 트랙 처리):** 오디오에서 유효한 베이스 노트가 감지되지 않은 경우에도 `status`는 `SUCCESS`로 반환되며, `events`는 빈 배열(`[]`), `metadata.midi_url`은 `null`, `ascii_tab`은 `"⚠️ 감지된 베이스 노트가 없습니다."`로 응답합니다.

**❌ 200 OK (작업 실패 — `FAILED`)**
추론 도중 예외가 발생했거나, 워커 비정상 종료(OOM 등) 이후 `@worker_ready.connect` 자가 치유(Self-healing)에 의해 고아 태스크가 정산된 상태입니다. 클라이언트는 폴링을 중단하고 오류를 안내해야 합니다.
```json
{
  "status": "FAILED",
  "task_id": "550e8400-e29b-41d4-a716-446655440000",
  "error": "Orphaned task: Worker restarted or died unexpectedly during processing."
}
```

**❌ 404 Not Found**
존재하지 않거나 잘못된 `task_id`로 조회했을 때 발생합니다.
```json
{
  "detail": "Task not found"
}
```

---

## 3. 결과 파일 다운로드 (Static File Serving)

추론이 완료된 태스크 샌드박스 디렉토리(`outputs/{task_id}/`) 내 오디오 및 MIDI 파일을 정적 파일로 제공합니다. 클라이언트는 경로를 직접 조합하지 말고 `GET /tasks/{task_id}` 응답의 `metadata.*_url` 필드를 그대로 사용하는 것을 권장합니다.

* **URL:** `/downloads/{task_id}/{filename}`
* **Method:** `GET`
* **제공 파일:**
  * `bass.wav`: 분리된 베이스 트랙
  * `bassless_backing.wav`: 베이스가 제거된 연습용 MR (Drums + Vocals + Other 합산)
  * `{task_id}.mid`: 물리적 타이밍(Unquantized)이 보존된 표준 MIDI 파일 *(노트 미검출 시 미생성)*
* **보존 정책 (Queue-Aware TTL):** 결과 파일은 **추론 완료 시점으로부터 1시간(3,600초)** 동안 유지된 후 자동 삭제됩니다. 만료된 파일 요청 시 `404 Not Found`가 반환됩니다.

---

## 4. 데이터 사전 (Data Dictionary)

### 4.1. `metadata` (`TranscriptionMetadata`)
| Field | Type | Description |
| :--- | :--- | :--- |
| `task_id` | string | 작업 고유 UUID |
| `model_version` | string | 사용된 분리·채보 모델 버전 식별자 (기본값: `"demucs-htdemucs-v4.1_crepe-tiny"`) |
| `processing_time_ms` | float | 채보 파이프라인(CREPE, 파싱, Viterbi, 양자화, MIDI 렌더링) 소요 시간 (ms 단위, Demucs 음원 분리 시간 제외) |
| `bass_audio_url` | string \| null | 분리된 베이스 트랙 다운로드 상대 경로 |
| `bassless_audio_url` | string \| null | 베이스 제외 MR 트랙 다운로드 상대 경로 |
| `midi_url` | string \| null | 추출된 MIDI 파일 다운로드 상대 경로 (감지된 노트가 없으면 `null`) |

### 4.2. `events[]` (`BassNoteEvent`)
| Field | Type | Constraints | Description |
| :--- | :--- | :--- | :--- |
| `start_time` | float | 소수점 3자리 반올림 | 물리적 오디오 기준 노트 발생 시간 (초 단위, 예: `0.08`) |
| `duration` | float | `> 0.0`, 소수점 3자리 반올림 | 노트의 물리적 지속 시간 (초 단위, `PitchParser` 역산 및 양자화 병합 반영, 최소 `0.001`s 보장) |
| `midi_note` | int | 표준 MIDI 번호 | 추출된 피치의 MIDI 노트 번호 (개방현 기준: B0=`23`, E1=`28`, A1=`33`, D2=`38`, G2=`43`) |
| `string_idx` | int \| null | `0 ~ 4` | **5현 베이스 표준 기준** 운지 현 인덱스:<br>• `0`: 5번줄 **B현** *(유효 Low B 음역 감지 시에만 동적 활성화)*<br>• `1`: 4번줄 **E현**<br>• `2`: 3번줄 **A현**<br>• `3`: 2번줄 **D현**<br>• `4`: 1번줄 **G현** |
| `fret` | int \| null | `0 ~ 24` | 운지 프렛 번호 (`0` = 개방현, `1~24` = 프렛) |
| `confidence` | float | `0.0 ~ 1.0`, 소수점 3자리 반올림 | AI 모델(CREPE)의 피치 예측 신뢰도. UI에서 불확실한 노트의 투명도를 낮추거나 고스트 노트로 표시할 때 활용 |

---
💡 **Frontend Implementation Tip (프론트엔드 연동 팁):**
* 단순 텍스트 출력에는 `ascii_tab`을 `<pre>` 또는 코드 블록으로 렌더링할 수 있으며, 인터랙티브 타브(노트 클릭, 재생바 동기화 등) 구현 시에는 `events` 배열의 `start_time`, `duration`, `string_idx`, `fret` 데이터를 직접 사용하는 것을 권장합니다.
* `events`는 5현 표준 인덱싱(`0=B ~ 4=G`)을 따르므로, 4현 전용 UI를 렌더링할 때는 `string_idx == 0` 존재 여부를 확인하여 4현/5현 악보 줄 수를 동적으로 전환해야 합니다.
