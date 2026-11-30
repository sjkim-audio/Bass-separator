import os
import time
import uuid
import shutil
from pathlib import Path
from contextlib import asynccontextmanager

# 윈도우 환경 DLL 충돌 방지
os.environ["KMP_DUPLICATE_LIB_OK"] = "TRUE"

from fastapi import FastAPI, File, UploadFile, HTTPException, Depends
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

# DB 의존성 및 ORM 모델 임포트
from sqlalchemy.ext.asyncio import AsyncSession
from app.database.core import get_db
from app.database.models import TranscriptionTask, TaskStatus

# Celery 비동기 워커 태스크 임포트
from app.worker import run_pipeline_celery_task

# 실행 작업 디렉토리(CWD)에 무관한 절대 경로 통일
APP_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = APP_DIR.parent
UPLOAD_DIR = APP_DIR / "temp_uploads"
RESULT_DIR = Path(os.getenv("RESULT_DIR", str(PROJECT_ROOT / "outputs"))).resolve()

UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
RESULT_DIR.mkdir(parents=True, exist_ok=True)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 파일 시스템 TTL 스캔 (만료된 샌드박스 폴더 강제 삭제)
    # * DB 고아 태스크(PROCESSING -> FAILED) 정산은 app/worker.py의 @worker_ready.connect에서 전담
    print("🧹 [Lifespan] 만료된 샌드박스 디렉토리 스캔 중...")
    now = time.time()
    if RESULT_DIR.exists():
        for item_path in RESULT_DIR.iterdir():
            if item_path.is_dir():
                if now - item_path.stat().st_mtime > 3600:
                    shutil.rmtree(item_path, ignore_errors=True)
                    print(f"🗑️ [Lifespan] 만료된 샌드박스 삭제 완료: {item_path.name}")
    yield


app = FastAPI(
    title="Bass Transcription API",
    description="Distributed bass separation and E2E transcription with Celery and PostgreSQL.",
    lifespan=lifespan,
)

# 정적 파일 서빙: 절대 경로 기준 outputs 폴더 전체를 라우팅
app.mount("/api/v1/downloads", StaticFiles(directory=str(RESULT_DIR)), name="downloads")


@app.post("/api/v1/transcribe")
async def transcribe_audio(
    file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db),
):
    MAX_SIZE = 50 * 1024 * 1024
    content = await file.read()
    if len(content) > MAX_SIZE:
        raise HTTPException(status_code=413, detail="File too large (Max 50MB)")

    task_id = str(uuid.uuid4())
    # 경로 순회(Path Traversal) 방지: OS 구분자 정규화 후 파일명만 추출
    safe_filename = os.path.basename((file.filename or "").replace("\\", "/")) or "audio.wav"
    temp_file_path = UPLOAD_DIR / f"{task_id}_{safe_filename}"

    # 메모리에 로드된 바이트 배열을 즉시 디스크에 기록하여 I/O 블로킹 최소화
    with open(temp_file_path, "wb") as f:
        f.write(content)

    # [DB Insert] 작업 수락 시 즉각 PENDING 레코드 생성
    new_task = TranscriptionTask(id=task_id, status=TaskStatus.PENDING)
    db.add(new_task)
    await db.commit()

    # [Celery Dispatch] Redis 브로커 장애 시 고아 레코드/임시 파일 누수 방어 및 503 반환
    try:
        run_pipeline_celery_task.delay(task_id, str(temp_file_path))
    except Exception as e:
        temp_file_path.unlink(missing_ok=True)
        try:
            new_task.status = TaskStatus.FAILED
            new_task.error_log = f"Failed to enqueue task to Celery broker: {repr(e)}"
            await db.commit()
        except Exception as db_err:
            print(f"⚠️ [{task_id}] 브로커 장애 롤백 중 DB 갱신 실패: {repr(db_err)}")
        raise HTTPException(
            status_code=503,
            detail="Task queue broker is temporarily unavailable. Please try again later.",
        )

    return JSONResponse(
        status_code=202,
        content={
            "status": TaskStatus.PENDING.value,
            "task_id": task_id,
            "message": "Inference successfully enqueued to Celery worker.",
        },
    )


@app.get("/api/v1/tasks/{task_id}")
async def get_status(task_id: str, db: AsyncSession = Depends(get_db)):
    # [DB Select] 파일 시스템 접근 없이 PK(id) 기반 초고속 데이터베이스 조회
    task = await db.get(TranscriptionTask, task_id)

    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    response = {"status": task.status.value, "task_id": task_id}

    if task.status == TaskStatus.SUCCESS and task.result_metadata:
        response.update(task.result_metadata)
    elif task.status == TaskStatus.FAILED and task.error_log:
        response["error"] = task.error_log

    return response
