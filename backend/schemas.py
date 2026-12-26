"""Pydantic request schemas for the RelateDB FastAPI backend."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class PatientCreateRequest(BaseModel):
    patient_id: str = Field(..., min_length=1, max_length=64)
    display_name: str | None = None
    age: int | None = None
    egfr: float | None = None
    doctor_id: str | None = None
    doctor_name: str | None = None
    add_drugs: list[str | dict[str, Any]] = Field(default_factory=list)
    conditions: list[str] = Field(default_factory=list)
    prior_adverse_effects: list[str | dict[str, Any]] = Field(default_factory=list)
    allergies: list[str | dict[str, Any]] = Field(default_factory=list)


class PatientStateRequest(BaseModel):
    add_drugs: list[str | dict[str, Any]] | None = None
    remove_drugs: list[str | dict[str, Any]] | None = None
    conditions: list[str] | None = None
    remove_conditions: list[str] | None = None
    prior_adverse_effects: list[str | dict[str, Any]] | None = None
    allergies: list[str | dict[str, Any]] | None = None
    egfr: float | None = None
    age: int | None = None
    turn: int = 1
    drug_reason: str | None = None
    doctor_id: str | None = None
    doctor_name: str | None = None
    stop_reason: str | None = None
    stop_outcome: str | None = None
    stopped_at: str | None = None


class MechanisticPairRequest(BaseModel):
    drug_a: str
    drug_b: str
    threshold: float = 0.50


class AuditRequest(BaseModel):
    drugs: list[str] = Field(default_factory=list)
    foods: list[str] = Field(default_factory=list)
    disease: str = ""


class SubstituteRequest(BaseModel):
    target_drug: str = ""
    remaining_drugs: list[str] = Field(default_factory=list)


class DietaryRequest(BaseModel):
    drugs: list[str] = Field(default_factory=list)
    foods: list[str] = Field(default_factory=list)


class RepurposeRequest(BaseModel):
    disease: str = ""
    regimen: list[str] = Field(default_factory=list)
    target_drug: str = ""


class CypherRequest(BaseModel):
    cypher: str = ""


class OptimizeRequest(BaseModel):
    prefer_k24_available: bool = False
    country: str | None = None


class K24LookupRequest(BaseModel):
    drug_names: list[str] = Field(default_factory=list)
    country: str = "ID"
    in_stock_only: bool = True
    limit: int = 10


class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)
    country: str | None = None


class ChatRequest(BaseModel):
    message: str
    history: list[dict[str, Any]] = Field(default_factory=list)
    patient_id: str | None = None
    country: str | None = None
    api_key: str | None = None
    model: str | None = None
    orchestrate: bool = True


class PresentationLiveRequest(BaseModel):
    question_id: str = Field(..., min_length=2, max_length=16)
    model: str | None = None
    api_key: str | None = None

