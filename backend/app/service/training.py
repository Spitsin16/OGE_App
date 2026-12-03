from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.exceptions.exception_classes import InvalidTrainingError
from sqlalchemy import select
from backend.app.models.task import ExamTask
from backend.app.models.training import Training, TrainingSelectionMode, TrainingItem

class TrainingService:
    def __init__(self, db: AsyncSession):
        self.db = db
    
    async def create_training(self, user_id: int, exam_task_ids: list[int]):

        if not exam_task_ids:
            raise InvalidTrainingError("Trainig must have at least one task")

        if len(exam_task_ids) != len(set(exam_task_ids)):
            raise InvalidTrainingError("Duplicate tasks are not allowed")
        
        exam_tasks = ( await self.db.scalars(select(ExamTask).where(ExamTask.id.in_(exam_task_ids)))).all()

        if len(exam_tasks) != len(exam_task_ids):
            raise InvalidTrainingError("One or more tasks do not exist")
        
        exam_task_by_ids = {}

        for exam_task in exam_tasks:
            exam_task_by_ids[exam_task.id] = exam_task 
        
        try:
            training = Training(
                user_id = user_id,
                selection_mode = TrainingSelectionMode.manual)
            
            self.db.add(training)

            await self.db.flush()
            training_items = []
            for position, exam_task_id in enumerate(exam_task_ids, start = 1):
                training_item = TrainingItem(
                    training_id = training.id,
                    exam_task_id = exam_task_id,
                    position = position)
                
                training_items.append(training_item)
                self.db.add(training_item)

            await self.db.flush()
            items=[]
            for item in training_items:
                training_item = {"id": item.id,
                                 "task_id": exam_task_by_ids[item.exam_task_id].task_id,
                                 "exam_task_id": item.exam_task_id,
                                 "position": item.position}
                items.append(training_item)
            
            result = {"id": training.id,
                      "selection_mode": training.selection_mode,
                      "items": items}
            
            await self.db.commit()
            return result
                
        except Exception:
            await self.db.rollback()
            raise
        