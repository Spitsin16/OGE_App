from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.models.task import Task, TaskItem, TaskMaterial, TaskOption, ExamTask
from backend.app.exceptions.exception_classes import TaskNotFoundError, AudioNotFoundError, InvalidExamParametersError
from sqlalchemy import select, or_
from backend.app.schemas.task import TaskResponse, ExamTaskResponse
from pathlib import Path

class TaskService:
    def __init__(self, db:AsyncSession):
        self.db = db
    
    async def get_group_task(self, task_id:int):
        task = await self.db.get(Task, task_id)

        if task is None:
            raise TaskNotFoundError("Task not found")
        
        items = (await self.db.scalars(select(TaskItem).where(TaskItem.task_id == task_id).order_by(TaskItem.position))).all()
        materials = ( await self.db.scalars(select(TaskMaterial).where(TaskMaterial.task_id == task_id).order_by(TaskMaterial.id))).all()
        options = (await self.db.scalars(select(TaskOption).where(TaskOption.task_id == task_id).order_by(TaskOption.position))).all()
        exam_task_ids = (await self.db.scalars(select(ExamTask.id).where(ExamTask.task_id==task_id).order_by(ExamTask.exam_number))).all()

        return TaskResponse(
            id=task.id,
            exam_part=task.exam_part,
            task_type=task.task_type,
            instruction=task.instruction,
            materials=materials,
            items=items,
            options=options,
            exam_task_ids=exam_task_ids
        )
    async def get_exam_task_in_group(self, task_id: int, exam_task_id: int):
        exam_task = await self.db.scalar(select(ExamTask).where(ExamTask.id==exam_task_id, ExamTask.task_id==task_id))
        if exam_task is None:
            raise TaskNotFoundError("Task not found")
        
        return exam_task
    
    async def get_exam_task_by_number(self, exam_part: str, exam_number: int):

        if exam_part not in ("written", "oral"):
            raise InvalidExamParametersError("Invalid exam part")

        if exam_part == "written" and not 1 <= exam_number <= 35:
            raise InvalidExamParametersError("Invalid written exam number")

        if exam_part == "oral" and not 1 <= exam_number <= 3:
            raise InvalidExamParametersError("Invalid oral exam number")

        tasks = (await self.db.scalars(select(ExamTask).join(Task, Task.id == ExamTask.task_id).where(ExamTask.exam_number==exam_number, Task.exam_part==exam_part))).all()
        
        return tasks

    async def get_one_task(self, task_id: int, exam_task_id: int):

        exam_task = await self.get_exam_task_in_group(task_id, exam_task_id)

        task = await self.db.get(Task, task_id)

        items = (await self.db.scalars(select(TaskItem).where(TaskItem.exam_task_id==exam_task_id,TaskItem.task_id==task_id).order_by(TaskItem.position))).all()

        materials = (await self.db.scalars(select(TaskMaterial).where(TaskMaterial.task_id==task.id))).all()

        item_ids = [item.id for item in items]

        options = (await self.db.scalars(select(TaskOption).where(TaskOption.task_id == task_id,or_(TaskOption.task_item_id.is_(None),TaskOption.task_item_id.in_(item_ids),),).order_by(TaskOption.position))).all()

        return ExamTaskResponse(
            id=exam_task.id,
            task_id=task.id,
            exam_number=exam_task.exam_number,
            exam_part=task.exam_part,
            task_type=task.task_type,
            instruction=task.instruction,
            materials=materials,
            items=items,
            options=options,
        )
    
    async def get_audio_material(self, material_id: int):
        material = await self.db.get(TaskMaterial, material_id)

        if material is None or material.material_type != "audio":
            raise AudioNotFoundError("Audio not found")
        
        if material.file_path is None:
            raise AudioNotFoundError("Audio not found")
        
        project_root = Path(__file__).resolve().parents[3]
        media_dir = (project_root / "media").resolve()
        file_path = (project_root / material.file_path).resolve()

        if not file_path.is_relative_to(media_dir) or not file_path.is_file():
            raise AudioNotFoundError("Audio file not found")

        return file_path
   
        

    
     