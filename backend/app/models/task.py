from enum import Enum
from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field


class TaskType(str, Enum):
    READING = "reading"
    DIALOGUE = "dialogue"
    MONOLOGUE = "monologue"
    RETELLING = "retelling"


class DialogueQuestion(BaseModel):
    index: int
    text: str


class TaskItem(BaseModel):
    id: int
    title: Optional[str] = None
    content: Optional[str] = ""
    instructions: Optional[str] = ""
    theme_type: Optional[str] = None
    image_url: Optional[str] = None
    questions: Optional[List[DialogueQuestion]] = None


class TaskResponse(BaseModel):
    task_id: int
    task_type: str
    title: Optional[str] = None
    content: Optional[str] = ""
    instructions: Optional[str] = ""
    theme_type: Optional[str] = None
    image_url: Optional[str] = None
    questions: Optional[List[DialogueQuestion]] = None


class TasksListResponse(BaseModel):
    reading: List[TaskItem] = Field(default_factory=list)
    dialogue: List[TaskItem] = Field(default_factory=list)
    monologue: List[TaskItem] = Field(default_factory=list)
    retelling: Optional[List[TaskItem]] = Field(default_factory=list)
