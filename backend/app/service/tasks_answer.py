from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.service.tasks import TaskService, Task
from backend.app.exceptions.exception_classes import (
    InvalidTaskAnswersError,
    TrainingAlreadyCompletedError,
    TrainingItemAlreadyAnsweredError,
)
from sqlalchemy import select
from backend.app.models.task import TaskItem
from backend.app.models.task_attempt import AttemptMode,ExamTaskResult,TaskAttempt,TaskItemAnswer
from backend.app.models.training import Training, TrainingItem

class TaskAnswerService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def answer_task(self, task_id: int, exam_task_id: int, answers: list[dict], user_id: int, training_item_id: int | None = None):

        service = TaskService(self.db)

        exam_task = await service.get_exam_task_in_group(task_id, exam_task_id)

        if training_item_id is not None:
            training = await self.db.scalar(
                select(Training)
                .join(TrainingItem, TrainingItem.training_id == Training.id)
                .where(
                    TrainingItem.id == training_item_id,
                    Training.user_id == user_id,
                    TrainingItem.exam_task_id == exam_task_id,
                )
                .with_for_update(of=Training)
            )

            if training is None:
                raise InvalidTaskAnswersError("Training item not found or does not match the task")

            if training.completed_at is not None:
                raise TrainingAlreadyCompletedError("Training is already completed")

        task = await self.db.get(Task, task_id)
        

        auto_check_task_types = {
            "listening_1_4",
            "listening_5",
            "listening_6_11",
            "reading_12",
            "reading_13_19",
            "grammar_20_28",
            "word_formation_29_34",
        }

        if task.exam_part != "written" or task.task_type not in auto_check_task_types:
            raise InvalidTaskAnswersError("Automatic check is unavailable for this task")

        if exam_task.exam_number == 5:
            max_score = 5
        elif exam_task.exam_number == 12:
            max_score = 6
        else:
            max_score = 1

        items =  (await self.db.scalars(select(TaskItem).where(TaskItem.task_id==task_id, TaskItem.exam_task_id==exam_task_id))).all()

        item_ids = [item.id for item in items]
        for answer in answers:
            if answer.task_item_id not in item_ids:
                raise InvalidTaskAnswersError("Answer does not belong to this task")

        answer_ids = [answer.task_item_id for answer in answers]
        if len(answer_ids) != len(set(answer_ids)):
            raise InvalidTaskAnswersError("Duplicate answer for task item")

        checked_result = []

        for item in items:
            if item.id not in answer_ids:
                checked_result.append({"task_item_id": item.id, "is_correct": None, "score": 0})
            else:
                for answer in answers:
                    if item.id == answer.task_item_id:
                        normalized_answers = []
                        for correct_answer in item.correct_answers:
                            normalized_answer = correct_answer.strip().casefold()
                            normalized_answers.append(normalized_answer)

                        if not answer.answer.strip():
                            checked_result.append({"task_item_id": item.id, "is_correct": None, "score": 0})
                        elif answer.answer.strip().casefold() in normalized_answers:
                            checked_result.append({"task_item_id": item.id, "is_correct": True, "score": 1})
                        else:
                            checked_result.append({"task_item_id": item.id, "is_correct": False, "score": 0})
                        break
        total_score = 0
        for res in checked_result:
            total_score += res["score"]

        try:
            if training_item_id is None:
                attempt_mode = AttemptMode.free_practice
            else:
                attempt_mode = AttemptMode.training
                existing_training_item = (await self.db.scalars(select(TaskAttempt).where(TaskAttempt.training_item_id==training_item_id))).all()
                if existing_training_item:
                    raise TrainingItemAlreadyAnsweredError("This training task has already been answered")
            
            attempt = TaskAttempt(user_id=user_id,
                                        task_id=task_id,
                                        mode=attempt_mode,
                                        training_item_id=training_item_id,)

            self.db.add(attempt)
            await self.db.flush()

            result = ExamTaskResult(attempt_id=attempt.id,
                                    exam_task_id=exam_task_id,
                                    score=total_score,
                                    max_score=max_score)
            self.db.add(result)
            await self.db.flush()
            for checked_answer in checked_result:
                answer_text = None

                for answer in answers:
                    if answer.task_item_id == checked_answer["task_item_id"]:
                        if answer.answer.strip():
                            answer_text = answer.answer
                        break

                item_answer = TaskItemAnswer(
                    exam_task_result_id=result.id,
                    task_item_id=checked_answer["task_item_id"],
                    answer=answer_text,
                    is_correct=checked_answer["is_correct"],
                )
                self.db.add(item_answer)

            await self.db.commit()

        except Exception:
            await self.db.rollback()
            raise

        return {"max_score": max_score,
                "total_score": total_score,
                "answers": checked_result}
