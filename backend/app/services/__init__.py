"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.case import CaseService
from app.services.category import CategoryService
from app.services.annotation import AnnotationService
from app.services.model import ModelService
from app.services.prediction import PredictionService
from app.services.confidence import ConfidenceService
from app.services.review import ReviewService
from app.services.feedback import FeedbackService
from app.services.metric import MetricService
from app.services.entity import EntityService
from app.services.keyword import KeywordService
from app.services.batch import BatchService
from app.services.source import SourceService
from app.services.export import ExportService
from app.services.audit import AuditService
from app.services.threshold import ThresholdService
from app.services.retrain import RetrainService
from app.services.comparison import ComparisonService
from app.services.tag import TagService
from app.services.overdue import OverdueService
from app.services.sibling_review import band_service, ticket_service

SERVICES: dict[str, BaseModuleService] = {
    "case": CaseService(),
    "category": CategoryService(),
    "annotation": AnnotationService(),
    "model": ModelService(),
    "prediction": PredictionService(),
    "confidence": ConfidenceService(),
    "review": ReviewService(),
    "feedback": FeedbackService(),
    "metric": MetricService(),
    "entity": EntityService(),
    "keyword": KeywordService(),
    "batch": BatchService(),
    "source": SourceService(),
    "export": ExportService(),
    "audit": AuditService(),
    "threshold": ThresholdService(),
    "retrain": RetrainService(),
    "comparison": ComparisonService(),
    "tag": TagService(),
    "overdue": OverdueService(),
    # 同级类别复核区间设置（同一领域服务的多个路由别名）。
    "review_band": band_service,
    "review-band": band_service,
    "review_interval": band_service,
    "review-interval": band_service,
    "review_range": band_service,
    "review-range": band_service,
    "sibling_band": band_service,
    "sibling-band": band_service,
    "sibling_interval": band_service,
    "sibling-interval": band_service,
    "peer_review_band": band_service,
    "复核区间": band_service,
    "同级复核区间": band_service,
    # 候选复核单（同一领域服务的多个路由别名）。
    "candidate_ticket": ticket_service,
    "candidate-ticket": ticket_service,
    "candidate_review": ticket_service,
    "candidate-review": ticket_service,
    "candidate": ticket_service,
    "sibling_review": ticket_service,
    "sibling-review": ticket_service,
    "peer_review": ticket_service,
    "peer-review": ticket_service,
    "review_candidate": ticket_service,
    "review-candidate": ticket_service,
    "候选复核单": ticket_service,
    "候选单": ticket_service,
    "同级复核单": ticket_service,
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
