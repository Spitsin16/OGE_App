from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.models.task import Task
from backend.app.exceptions.exception_classes import TaskNotFoundError

class TaskService:
    def __init__(self, db:AsyncSession):
        self.db = db
    
    async def get_task(self, task_id:int):
        finding_task = await self.db.get(Task, task_id)

        if finding_task is None:
            raise TaskNotFoundError("Task not found")

        return finding_task
    
     