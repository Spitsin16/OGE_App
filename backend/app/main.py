from fastapi import FastAPI

from backend.app.exceptions.exception_handlers import register_exception_handlers
from backend.app.routers import auth, student_profile, tasks, tasks_answer, training, ai_check, speech_reading, oral_assessment, audit, daily_plan

app = FastAPI(title="OGE")

register_exception_handlers(app)


@app.get("/health")
def check_health():
    return {"status": "ok"}


app.include_router(auth.router)
app.include_router(student_profile.router)
app.include_router(tasks.router)
app.include_router(tasks_answer.router)
app.include_router(training.router)
app.include_router(ai_check.router)
app.include_router(speech_reading.router)
app.include_router(oral_assessment.router)
app.include_router(audit.router)
app.include_router(daily_plan.router)
