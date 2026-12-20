from pydantic import BaseModel, Field, model_validator


class FunctionScopeRequest(BaseModel):
    function_id: int | None = Field(default=None, gt=0)
    source_revision: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def require_source_revision(self):
        if self.function_id is not None and not self.source_revision:
            raise ValueError("指定函数 ID 时必须提供源码版本")
        return self
