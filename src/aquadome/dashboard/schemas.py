"""Request bodies (pydantic) for the dashboard API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

RoleName = Literal["admin", "analyst", "partner", "client"]


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=256)
    new_password: str = Field(max_length=256)


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    display_name: str = Field(default="", max_length=128)
    email: str | None = Field(default=None, max_length=255)
    organization: str = Field(default="", max_length=128)
    role: RoleName
    tenant_id: str = Field(default="aquadome", max_length=64)
    password: str | None = Field(default=None, max_length=256)  # omitted -> generated

    @field_validator("username")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.lower()


class UserUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=255)
    organization: str | None = Field(default=None, max_length=128)
    role: RoleName | None = None
    tenant_id: str | None = Field(default=None, max_length=64)
    is_active: bool | None = None


class ProfileUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=128)
    email: str | None = Field(default=None, max_length=255)


class InferenceDefaults(BaseModel):
    default_model_id: str | None = None
    confidence: float | None = Field(default=None, ge=0.05, le=0.95)
    iou: float | None = Field(default=None, ge=0.1, le=0.95)
    imgsz: int | None = Field(default=None, ge=320, le=1920)
    video_stride: int | None = Field(default=None, ge=1, le=60)


class ModelUpdate(BaseModel):
    display_name: str | None = Field(default=None, max_length=128)
    description: str | None = Field(default=None, max_length=2000)
    enabled: bool | None = None
    role: Literal["default", "standby", "candidate"] | None = None


class RerunRequest(BaseModel):
    model_id: str | None = None
    confidence: float | None = Field(default=None, ge=0.05, le=0.95)
    iou: float | None = Field(default=None, ge=0.1, le=0.95)
    imgsz: int | None = Field(default=None, ge=320, le=1920)
    video_stride: int | None = Field(default=None, ge=1, le=60)
    tiling: Literal["auto", "on", "off"] | None = None


class AnnotationBox(BaseModel):
    class_name: str = Field(max_length=32)
    x1: float
    y1: float
    x2: float
    y2: float
    origin: Literal["model", "human"] = "human"
    detection_id: int | None = None


class FrameAnnotations(BaseModel):
    boxes: list[AnnotationBox] = Field(default_factory=list, max_length=500)
    note: str = Field(default="", max_length=500)


class FeedCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    kind: Literal["rtsp", "rtmp", "http", "media", "device"]
    source: str = Field(min_length=1, max_length=1024)
    model_id: str | None = None
    tenant_id: str | None = None
    confidence: float | None = Field(default=None, ge=0.05, le=0.95)
    iou: float | None = Field(default=None, ge=0.1, le=0.95)
    target_fps: float | None = Field(default=None, ge=0.5, le=30)


class DatasetCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    tenant_scope: str | None = Field(default=None, max_length=64)
    min_frames: int = Field(default=30, ge=4, le=100000)


class TrainingCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    dataset_id: str
    base_model_id: str = "rfdetr-small-coco"
    backend: Literal["rfdetr", "dry-run"] = "rfdetr"
    epochs: int = Field(default=20, ge=1, le=500)
    batch_size: int = Field(default=4, ge=1, le=128)
    grad_accum_steps: int = Field(default=4, ge=1, le=64)
    lr: float = Field(default=1e-4, gt=0, le=1e-1)


class NarrativeRequest(BaseModel):
    audience: Literal["agency", "partner", "internal"] = "agency"
