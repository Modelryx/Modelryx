"""SQLAlchemy persistence models grouped by domain."""

from modelryx.models.actions import AIActionExecution, AIActionProposal
from modelryx.models.ai_capacity import AiCapacityReservation
from modelryx.models.approvals import (
    ApprovalReviewerDelegation,
    RevisionApprovalDecision,
    RevisionApprovalRequest,
)
from modelryx.models.artifacts import (
    Artifact,
    ArtifactFile,
    ContentBlob,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
    RevisionContentSnapshotArtifact,
)
from modelryx.models.assistant import AiConversation, AiMessage, AiToolExecution
from modelryx.models.attachments import AdditionalFileStage, Attachment, AttachmentCheckout
from modelryx.models.audit import AuditLog
from modelryx.models.bom import BomLine, BomViewRevision, RevisionRelationship
from modelryx.models.cad import (
    CADCommitPlan,
    CADExecution,
    CADOperationPlan,
    CADSession,
    PartDraft,
)
from modelryx.models.change_requests import (
    ChangeRequest,
    ChangeRequestDecision,
    ChangeRequestItem,
    ChangeRequestStage,
)
from modelryx.models.clash_exceptions import ClashException
from modelryx.models.classification import (
    ItemCadName,
    ItemClassification,
    PartClass,
    PartClassAttribute,
)
from modelryx.models.common import utcnow
from modelryx.models.comparisons import (
    RevisionComparison,
    RevisionComparisonChange,
    RevisionComparisonDomain,
    RevisionComparisonExplanation,
)
from modelryx.models.duplicates import DuplicateCandidate, DuplicateCheck, DuplicateFeedback
from modelryx.models.engineering_changes import (
    EngineeringChange,
    EngineeringChangeRevision,
    EngineeringChangeSubmission,
    RevisionRelease,
)
from modelryx.models.identity import AuthSession, LoginAttempt, McpToken, User
from modelryx.models.items import Item, ItemNumberTemplate, Part, Revision
from modelryx.models.knowledge import (
    AiDocument,
    AiSearchFeedback,
    AiSearchSession,
    GlossaryTerm,
    KnowledgeChunk,
    KnowledgeIndexJob,
    KnowledgeRelation,
    KnowledgeSource,
)
from modelryx.models.metadata import MetadataExtraction
from modelryx.models.model_notes import ModelNote, ModelNoteReply
from modelryx.models.model_views import ModelView
from modelryx.models.notifications import NotificationDelivery, NotificationWebhook
from modelryx.models.organization import (
    ROLE_CATALOG,
    GroupMember,
    GroupRole,
    ProjectGroup,
    UserGroup,
)
from modelryx.models.personalization import Favorite, RecentlyViewedItem, UserNotification
from modelryx.models.projects import ItemDuplicateLink, ItemProject, Project, ProjectMember
from modelryx.models.schema_state import DatabaseSchema
from modelryx.models.staging import StagingFile, StagingSession
from modelryx.models.system import ApplicationSetting, WorkerHeartbeat
from modelryx.models.ui_views import UiSavedView
from modelryx.models.validation import (
    ValidationAIAnalysis,
    ValidationFinding,
    ValidationFindingAction,
    ValidationRun,
)
from modelryx.models.workspace import Checkout, DownloadBundle, ProcessingJob

__all__ = [
    "ClashException",
    "ItemCadName",
    "ItemClassification",
    "ModelNote",
    "ModelNoteReply",
    "ModelView",
    "PartClass",
    "PartClassAttribute",
    "DatabaseSchema",
    "utcnow",
    "User",
    "LoginAttempt",
    "AuthSession",
    "McpToken",
    "GroupMember",
    "GroupRole",
    "ProjectGroup",
    "ROLE_CATALOG",
    "UserGroup",
    "ApprovalReviewerDelegation",
    "RevisionApprovalRequest",
    "RevisionApprovalDecision",
    "ChangeRequest",
    "ChangeRequestDecision",
    "ChangeRequestItem",
    "ChangeRequestStage",
    "EngineeringChange",
    "EngineeringChangeRevision",
    "EngineeringChangeSubmission",
    "RevisionRelease",
    "AuditLog",
    "Item",
    "ItemNumberTemplate",
    "Revision",
    "MetadataExtraction",
    "Artifact",
    "ArtifactFile",
    "ContentBlob",
    "RevisionArtifactRelation",
    "RevisionContentSnapshot",
    "RevisionContentSnapshotArtifact",
    "BomViewRevision",
    "BomLine",
    "RevisionRelationship",
    "Attachment",
    "AdditionalFileStage",
    "AttachmentCheckout",
    "Favorite",
    "RecentlyViewedItem",
    "UserNotification",
    "NotificationDelivery",
    "NotificationWebhook",
    "Checkout",
    "ProcessingJob",
    "DownloadBundle",
    "UiSavedView",
    "AiDocument",
    "AiSearchSession",
    "AiSearchFeedback",
    "GlossaryTerm",
    "KnowledgeSource",
    "KnowledgeChunk",
    "KnowledgeRelation",
    "KnowledgeIndexJob",
    "RevisionComparison",
    "RevisionComparisonDomain",
    "RevisionComparisonChange",
    "RevisionComparisonExplanation",
    "AiConversation",
    "AiMessage",
    "AiToolExecution",
    "DuplicateCheck",
    "DuplicateCandidate",
    "DuplicateFeedback",
    "StagingSession",
    "StagingFile",
    "ValidationRun",
    "ValidationFinding",
    "ValidationAIAnalysis",
    "ValidationFindingAction",
    "AIActionProposal",
    "AIActionExecution",
    "AiCapacityReservation",
    "CADSession",
    "PartDraft",
    "CADOperationPlan",
    "CADExecution",
    "CADCommitPlan",
    "ApplicationSetting",
    "WorkerHeartbeat",
    "Part",
    "Project",
    "ProjectMember",
    "ItemDuplicateLink",
    "ItemProject",
]

# Attach PostgreSQL indexes after all model tables have been declared.
from modelryx.models import indexes as _indexes  # noqa: E402,F401
