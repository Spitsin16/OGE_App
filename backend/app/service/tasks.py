from sqlalchemy.ext.asyncio import AsyncSession
from backend.app.models.task import Task, TaskItem, TaskMaterial, TaskOption
from backend.app.exceptions.exception_classes import TaskNotFoundError, AudioNotFoundError
from sqlalchemy import select
from backend.app.schemas.task import TaskResponse
from pathlib import Path

class TaskService:
    def __init__(self, db:AsyncSession):
        self.db = db
    
    async def get_task(self, task_id:int):
        task = await self.db.get(Task, task_id)

        if task is None:
            raise TaskNotFoundError("Task not found")
        
        items = (await self.db.scalars(select(TaskItem).where(TaskItem.task_id == task_id).order_by(TaskItem.position))).all()
        materials = ( await self.db.scalars(select(TaskMaterial).where(TaskMaterial.task_id == task_id).order_by(TaskMaterial.id))).all()
        options = (await self.db.scalars(select(TaskOption).where(TaskOption.task_id == task_id).order_by(TaskOption.position))).all()

        return TaskResponse(
            id=task.id,
            exam_part=task.exam_part,
            task_type=task.task_type,
            instruction=task.instruction,
            materials=materials,
            items=items,
            options=options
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
   
        

    
     