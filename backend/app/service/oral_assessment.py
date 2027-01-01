import asyncio
import re
from asyncio import CancelledError
from contextlib import asynccontextmanager
from datetime import UTC, datetime

import httpx
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.exceptions.exception_classes import (
    AiCheckLimitError,
    AICheckUnavailableError,
    InvalidTaskAnswersError,
    TaskNotFoundError,
)
from backend.app.models.interview_question import InterviewQuestion
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.task import ExamTask, Task, TaskItem
from backend.app.models.task_attempt import AttemptMode, ExamTaskResult, TaskAttempt
from backend.app.schemas.oral_assessment import (
    InterviewEvaluation,
    MonologueEvaluation,
    OralAssessmentResponse,
)
from backend.app.service.access import AccessService
from backend.app.service.ai_quota import (
    lock_ai_reservation,
    release_ai_check,
    settle_ai_check,
)
from backend.app.service.audit import AuditService
from backend.app.service.speech_reading import SpeechReadingService
from backend.app.service.tasks import TaskService
from backend.app.service.training_ai import (
    CANCELLED_MESSAGE,
    ORAL_CLAIM_TIMEOUT,
    cancel_assessment,
    lock_training_for_item,
    training_check_expired,
)
from backend.app.utils import speechkit
from backend.app.utils.oral_prompt import build_oral_prompt
from backend.app.utils.oral_scoring import score_monologue
from backend.app.utils.reading_analysis import validate_reading_audio
from backend.app.utils.yandex_ai import ask_yandex


class OralAssessmentService:
    def __init__(self, db: AsyncSession):
        self.db = db

    @asynccontextmanager
    async def _claim(self, user_id: int, assessment_id: int, expected_status: str):
        """One worker per oral job, with no row lock during provider calls."""
        job = await self.db.scalar(
            select(OralAssessment)
            .where(
                OralAssessment.id == assessment_id, OralAssessment.user_id == user_id
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if job is None:
            raise TaskNotFoundError("Oral assessment not found")
        now = datetime.now(UTC)
        busy = (
            job.processing_started_at
            and job.processing_started_at > now - ORAL_CLAIM_TIMEOUT
        )
        if job.status != expected_status or busy:
            await self.db.commit()
            yield job, None
            return
        job.processing_started_at = now
        await self.db.commit()
        try:
            yield job, now
        except (Exception, CancelledError):
            await self.db.rollback()
            raise
        finally:
            # An expired worker must never clear a newer worker's claim.
            await self.db.execute(
                update(OralAssessment)
                .where(
                    OralAssessment.id == assessment_id,
                    OralAssessment.processing_started_at == now,
                )
                .values(processing_started_at=None)
                .execution_options(synchronize_session=False)
            )
            await self.db.commit()

    @staticmethod
    def _response(job: OralAssessment) -> OralAssessmentResponse:
        messages = {
            "pending": "Запись распознаётся и проверяется.",
            "failed": "Не удалось распознать запись. Попробуйте другую запись.",
            "cancelled": CANCELLED_MESSAGE,
            "needs_retry": "Некоторые ответы не удалось распознать. Перезапишите указанные ответы.",
            "completed": "Предварительная оценка по расшифровке; произношение по аудио не оценивалось, распознавание может ошибаться.",
        }
        return OralAssessmentResponse(
            id=job.id,
            task_id=job.task_id,
            exam_task_id=job.exam_task_id,
            training_item_id=job.training_item_id,
            exam_number=job.exam_number,
            status=job.status,
            result=job.evaluation,
            message=(
                "Проверка завершена."
                if job.status == "completed" and job.exam_number == 2
                else messages[job.status]
            ),
        )

    async def start(
        self,
        user_id: int,
        task_id: int,
        exam_task_id: int,
        answers: list[bytes],
        training_item_id: int | None = None,
        active_seconds: int | None = None,
    ) -> OralAssessmentResponse:
        exam = await TaskService(self.db).get_exam_task_in_group(task_id, exam_task_id)
        task = await self.db.get(Task, task_id)
        if task.exam_part != "oral" or (task.task_type, exam.exam_number) not in (
            ("speaking_interview", 2),
            ("speaking_monologue", 3),
        ):
            raise InvalidTaskAnswersError("This is not an interview or monologue task")
        number = exam.exam_number
        if len(answers) != 6 or (number == 3 and any(answers[1:])):
            raise InvalidTaskAnswersError(
                "Provide up to six interview recordings or one monologue recording"
            )
        if number == 3:
            answers = answers[:1]
        if not any(answers):
            raise InvalidTaskAnswersError("At least one recording is required")
        for audio in answers:
            if audio:
                validate_reading_audio(audio)
        if training_item_id is not None:
            await SpeechReadingService(self.db)._validate_training_item(
                user_id, exam_task_id, training_item_id
            )
        items = (
            await self.db.scalars(
                select(TaskItem).where(
                    TaskItem.exam_task_id == exam_task_id, TaskItem.task_id == task_id
                )
            )
        ).all()
        if len(items) != 1 or not items[0].prompt:
            raise InvalidTaskAnswersError("Oral task has no valid prompt")
        task_text = items[0].prompt
        questions_snapshot = None
        if number == 2:
            questions = (
                await self.db.scalars(
                    select(InterviewQuestion)
                    .where(InterviewQuestion.exam_task_id == exam_task_id)
                    .order_by(InterviewQuestion.position)
                )
            ).all()
            if [question.position for question in questions] != [
                1,
                2,
                3,
                4,
                5,
                6,
            ] or any(not question.text.strip() for question in questions):
                raise InvalidTaskAnswersError("Interview questions are not available")
            if any(
                question.source_info.get("requires_review") for question in questions
            ):
                raise InvalidTaskAnswersError("Interview questions require review")
            questions_snapshot = [
                {"text": question.text, "verified": question.verified}
                for question in questions
            ]
        reservation_id = await AccessService(self.db).reserve_ai_check(
            user_id, "oral", number, training_item_id=training_item_id
        )
        try:
            operation_ids = []
            for audio in answers:
                operation_ids.append(
                    await speechkit.start_recognition(audio) if audio else None
                )
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            await release_ai_check(self.db, reservation_id)
            raise AICheckUnavailableError(
                "Speech recognition is temporarily unavailable"
            ) from error
        except (Exception, CancelledError):
            await release_ai_check(self.db, reservation_id)
            raise
        try:
            if training_item_id is not None:
                await SpeechReadingService(self.db)._validate_training_item(
                    user_id, exam_task_id, training_item_id, lock=True
                )
            job = OralAssessment(
                user_id=user_id,
                task_id=task_id,
                exam_task_id=exam_task_id,
                training_item_id=training_item_id,
                active_seconds=active_seconds,
                ai_check_id=reservation_id,
                exam_number=number,
                task_text=task_text,
                operation_ids=operation_ids,
                reference_operation_id=None,
                questions_snapshot=questions_snapshot,
                status="pending",
            )
            await lock_ai_reservation(self.db, reservation_id)
            self.db.add(job)
            await self.db.flush()
            response = self._response(job)
            await self.db.commit()
            return response
        except (Exception, CancelledError):
            await release_ai_check(self.db, reservation_id)
            raise

    async def get_result(
        self, user_id: int, assessment_id: int
    ) -> OralAssessmentResponse:
        # A paid job can finish after the period expires. Keep the basic score.
        async with self._claim(user_id, assessment_id, "pending") as (job, claimed_at):
            if claimed_at is None:
                response = self._response(job)
            else:
                response = await self._poll_result(job, claimed_at)
        if (await AccessService(self.db).resolve(user_id)).features.ai_tasks:
            return response
        basic = None
        if response.status == "completed" and response.result is not None:
            basic = {key: response.result.get(key) for key in ("score", "max_score")}
        return response.model_copy(update={"result": basic})

    async def _poll_result(
        self, job: OralAssessment, claimed_at: datetime
    ) -> OralAssessmentResponse:
        user_id, assessment_id = job.user_id, job.id
        ids, reference_id, number, task_text, questions_snapshot, previous = (
            job.operation_ids,
            job.reference_operation_id,
            job.exam_number,
            job.task_text,
            job.questions_snapshot,
            job.evaluation or {},
        )
        training_item_id = job.training_item_id
        expired = training_check_expired(job, claimed_at)
        try:

            async def recognize(operation_id):
                if operation_id is None:
                    return "completed", ""
                return await speechkit.poll_recognition(operation_id)

            cached = previous.get("recognized_answers", {})

            async def recognize_answer(index, operation_id):
                if str(index) in cached:
                    return "completed", cached[str(index)]
                return await recognize(operation_id)

            results = await asyncio.gather(
                *(
                    recognize_answer(index, operation_id)
                    for index, operation_id in enumerate(ids)
                )
            )
            if number == 2 and questions_snapshot:
                reference = (
                    "completed",
                    "\n".join(q["text"] for q in questions_snapshot),
                )
            elif number == 2 and reference_id:
                # Поддержка проверок, отправленных до сохранения вопросов.
                reference = await recognize(reference_id)
            else:
                reference = ("completed", "")
            statuses = [status for status, _ in results] + [reference[0]]
            if "pending" in statuses:
                if expired:
                    raise TimeoutError("Training recording is still pending")
                job = await self.db.scalar(
                    select(OralAssessment)
                    .where(
                        OralAssessment.id == assessment_id,
                        OralAssessment.user_id == user_id,
                    )
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
                if job is None:
                    raise TaskNotFoundError("Oral assessment not found")
                if job.status == "pending" and job.processing_started_at == claimed_at:
                    stored = dict((job.evaluation or {}).get("recognized_answers", {}))
                    for i, (state, transcript) in enumerate(results):
                        if (
                            ids[i] is not None
                            and state == "completed"
                            and (transcript or "").strip()
                        ):
                            stored[str(i)] = transcript
                    job.evaluation = {"recognized_answers": stored}
                return self._response(job)
            failed_positions = [
                i + 1
                for i, (state, transcript) in enumerate(results)
                if ids[i] is not None
                and (state == "failed" or not (transcript or "").strip())
            ]
            if (
                number == 2
                and failed_positions
                and reference[0] != "failed"
                and reference[1].strip()
            ):
                status = "needs_retry"
                evaluation = {
                    "retry_positions": failed_positions,
                    "recognized_answers": {
                        str(i): transcript
                        for i, (state, transcript) in enumerate(results)
                        if ids[i] is not None
                        and state == "completed"
                        and (transcript or "").strip()
                    },
                }
            elif (
                failed_positions
                or reference[0] == "failed"
                or (number == 2 and not (reference[1] or "").strip())
            ):
                status, evaluation = "failed", None
            else:
                transcripts = [result[1] or "" for result in results]
                model = InterviewEvaluation if number == 2 else MonologueEvaluation
                response = await ask_yandex(
                    build_oral_prompt(
                        number,
                        task_text,
                        transcripts,
                        reference[1] if not questions_snapshot else None,
                        [q["text"] for q in questions_snapshot]
                        if questions_snapshot
                        else None,
                    ),
                    model.model_json_schema(),
                )
                checked = model.model_validate_json(response)
                if number == 2:
                    details = []
                    for i, question in enumerate(checked.questions):
                        item = question.model_dump()
                        if questions_snapshot:
                            expected = re.findall(
                                r"\w+", questions_snapshot[i]["text"].casefold()
                            )
                            returned = re.findall(r"\w+", item["question"].casefold())
                            if expected != returned:
                                raise ValueError(
                                    "AI returned questions out of order or changed their wording"
                                )
                            item["question"] = questions_snapshot[i]["text"]
                        item["answer"] = transcripts[i]
                        if ids[i] is None:
                            item["score"] = 0
                            item["explanation"] = "Ответ не отправлен."
                        elif (
                            len(re.findall(r"\b[\w]+(?:['’][\w]+)*\b", transcripts[i]))
                            <= 1
                        ):
                            item["score"] = 0
                            item["explanation"] = (
                                "В распознанном ответе только одно слово; "
                                "по критериям ОГЭ нужен полный ответ. "
                                "Проверьте, правильно ли распознана запись."
                            )
                        details.append(item)
                    evaluation = {
                        "questions": details,
                        "score": sum(item["score"] for item in details),
                        "max_score": 6,
                        "question_source_transcript": reference[1],
                        "questions_verified": bool(questions_snapshot)
                        and all(
                            question["verified"] for question in questions_snapshot
                        ),
                    }
                else:
                    evaluation = score_monologue(checked, transcripts[0])
                status = "completed"
        except (
            httpx.HTTPError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            TimeoutError,
        ) as error:
            if not expired:
                raise AICheckUnavailableError(
                    "Oral assessment is temporarily unavailable"
                ) from error
            status, evaluation = "failed", None
        training = None
        if training_item_id is not None:
            training = await lock_training_for_item(self.db, user_id, training_item_id)
        job = await self.db.scalar(
            select(OralAssessment)
            .where(
                OralAssessment.id == assessment_id, OralAssessment.user_id == user_id
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if job is None:
            raise TaskNotFoundError("Oral assessment not found")
        if (
            job.status == "pending"
            and training is not None
            and training.completed_at is not None
        ):
            await cancel_assessment(self.db, job)
        if job.status == "pending" and job.processing_started_at == claimed_at:
            if status == "completed":
                if job.training_item_id is not None:
                    if training is None:
                        raise InvalidTaskAnswersError("Training item not found")
                    await SpeechReadingService(self.db)._validate_training_item(
                        user_id, job.exam_task_id, job.training_item_id
                    )
                attempt = TaskAttempt(
                    user_id=user_id,
                    task_id=job.task_id,
                    training_item_id=job.training_item_id,
                    active_seconds=job.active_seconds,
                    mode=AttemptMode.training
                    if job.training_item_id is not None
                    else AttemptMode.free_practice,
                )
                self.db.add(attempt)
                await self.db.flush()
                exam_result = ExamTaskResult(
                    attempt_id=attempt.id,
                    exam_task_id=job.exam_task_id,
                    score=evaluation["score"],
                    max_score=evaluation["max_score"],
                )
                self.db.add(exam_result)
                await self.db.flush()
                job.exam_task_result_id = exam_result.id
                if evaluation["score"] is not None:
                    exam_task = await self.db.get(ExamTask, job.exam_task_id)
                    task = await self.db.get(Task, job.task_id)
                    await AuditService(self.db).record_attempt(
                        user_id, exam_task, task, attempt
                    )
            job.status = status
            job.evaluation = evaluation
            if status in ("completed", "failed"):
                job.scoring_finished_at = datetime.now(UTC)
                await settle_ai_check(
                    self.db, job.ai_check_id, succeeded=status == "completed"
                )
        return self._response(job)

    async def retry_interview(
        self, user_id: int, assessment_id: int, answers: list[bytes]
    ) -> OralAssessmentResponse:
        job = await self.db.scalar(
            select(OralAssessment).where(
                OralAssessment.id == assessment_id, OralAssessment.user_id == user_id
            )
        )
        if job is None:
            raise TaskNotFoundError("Oral assessment not found")
        if job.exam_number != 2 or job.status != "needs_retry":
            raise InvalidTaskAnswersError(
                "This assessment does not need new recordings"
            )
        await AccessService(self.db).require_ai_access(user_id)
        required = set(job.evaluation["retry_positions"])
        supplied = {i + 1 for i, audio in enumerate(answers) if audio}
        if required != supplied:
            raise InvalidTaskAnswersError(
                "Provide recordings for exactly the requested positions"
            )
        for audio in answers:
            if audio:
                validate_reading_audio(audio)
        async with self._claim(user_id, assessment_id, "needs_retry") as (
            job,
            claimed_at,
        ):
            if claimed_at is None or set(job.evaluation["retry_positions"]) != required:
                raise AiCheckLimitError(
                    "Interview retry already in progress or completed"
                )
            return await self._retry_recordings(job, claimed_at, answers)

    async def _retry_recordings(
        self, job: OralAssessment, claimed_at: datetime, answers: list[bytes]
    ) -> OralAssessmentResponse:
        user_id, assessment_id = job.user_id, job.id
        try:
            new_ids = {
                i: await speechkit.start_recognition(audio)
                for i, audio in enumerate(answers)
                if audio
            }
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
            raise AICheckUnavailableError(
                "Speech recognition is temporarily unavailable"
            ) from error
        job = await self.db.scalar(
            select(OralAssessment)
            .where(
                OralAssessment.id == assessment_id, OralAssessment.user_id == user_id
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if job is None:
            raise TaskNotFoundError("Oral assessment not found")
        if job.status != "needs_retry" or job.processing_started_at != claimed_at:
            raise InvalidTaskAnswersError("Assessment has already been updated")
        ids = list(job.operation_ids)
        for index, operation_id in new_ids.items():
            ids[index] = operation_id
        job.operation_ids = ids
        job.last_retry_at = datetime.now(UTC)
        job.status = "pending"
        return self._response(job)
