from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr


class UpdateAdaptationTaskRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    completed: StrictBool
    expected_completed: StrictBool | None = None


class ArchiveAdaptationTasksRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_ids: list[StrictStr] = Field(min_length=1, max_length=100)
