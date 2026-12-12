
from django.urls import path

from ismp import eid_api
from ismp import placement_api
from ismp import schools
from ismp import service_escalation_api
from ismp.audit_log_api import (
    AuditLogActionsView,
    AuditLogActorsView,
    AuditLogDetailView,
    AuditLogListView,
)
from ismp.availability import ResolverAvailabilityView
from ismp.bff_views import SsoLogoutView, SsoSessionView
from ismp.booking_availability import AvailabilityView
from ismp.bookings import (
    BookingCalendarView,
    BookingCancelView,
    BookingCreateView,
    SchedulingRuleListView,
    SchedulingRuleView,
)
from ismp.campus_queue import CampusQueueView
from ismp.context_api import MeContextView, RoleContextView
from ismp.capital_approvals import CapitalRequisitionListView
from ismp.certificate_api import (
    CertificateDetailView,
    CertificateListView,
    CertificatePdfView,
    CertificatePublicToggleView,
    CertificateSignatureImageView,
    CertificateSignView,
    CertificateWorkDoneView,
    PublicCertificatePhotoView,
    PublicCertificatePhotosView,
    PublicCertificateSignatureImageView,
    PublicCertificateView,
)
from ismp.demo_login import DemoLoginView
from ismp.department_assignment import DepartmentAssignmentMethodView
from ismp.department_report import DepartmentReportView
from ismp.executive_report import ExecutiveReportView
from ismp.issuance import IssueListView, IssueReturnView
from ismp.operations_report import OperationsReportView
from ismp.overview import OverviewView
from ismp.queue_summary import QueueSummaryView
from ismp.rca import (
    RcaDetailView,
    RcaListCreateView,
    RcaReturnView,
    RcaSignOffView,
    RcaSubmitView,
)
from ismp.request_lifecycle import (
    RequestLifecycleView,
    RequestResourceOptionsView,
    RequestReviewView,
)
from ismp.requester_ticket_actions import (
    FeedbackLinkConfirmView,
    FeedbackLinkReopenView,
    RequesterTicketConfirmView,
    RequesterTicketReopenView,
)
from ismp.requisitions import (
    PendingRequisitionQueueView,
    RequisitionDecisionView,
    TicketRequisitionView,
)
from ismp.resources import (
    ResourceAdjustView,
    ResourceDetailView,
    ResourceListView,
    ResourceRetireView,
)
from ismp.sla_config_api import (
    SlaConfigView,
    SlaDefaultTargetsView,
    SlaHolidayDetailView,
    SlaHolidayListView,
    SlaWorkingHoursView,
)
from ismp.sla_escalations import (
    EscalateTicketView,
    SlaEscalationAcknowledgeView,
    SlaEscalationQueueView,
)
from ismp.sso_exchange import SsoTokenExchangeView
from ismp.team_workload import (
    TeamWorkloadMetricTicketsView,
    TeamWorkloadTicketsView,
    TeamWorkloadView,
)
from ismp.ticket_assignment import (
    AcceptTicketView,
    EligibleTechniciansView,
    ReassignTicketView,
    SelfAssignTicketView,
)
from ismp.ticket_attachments import (
    TicketAttachmentDownloadLinkView,
    TicketAttachmentDownloadView,
    TicketAttachmentListUploadView,
)
from ismp.ticket_details import TicketDetailsView
from ismp.ticket_export import TicketExportView
from ismp.ticket_feedback import (
    FeedbackLinkView,
    FeedbackSummaryView,
    TicketFeedbackView,
)
from ismp.ticket_priority import TicketPriorityChangeView
from ismp.ticket_progress import TicketProgressDetailsView
from ismp.ticket_search import TicketSearchView
from ismp.ticket_status import TicketStatusUpdateView
from ismp.ticket_transfer import TicketTransferView
from ismp.ticket_updates import TicketUpdatesView
from ismp.views import (
    CampusListView,
    CategoryDetailView,
    CategoryListView,
    DepartmentDetailView,
    DepartmentImageView,
    DepartmentListView,
    IncidentHistoryView,
    IncidentSubmissionView,
    IncidentTitleOptionDetailView,
    IncidentTitleOptionListView,
    ServiceCategoryDetailView,
    ServiceCategoryListView,
    ServiceSubcategoryDetailView,
    ServiceSubcategoryListView,
    ServiceTitleOptionDetailView,
    ServiceTitleOptionListView,
    SubcategoryDetailView,
    SubcategoryListView,
    download_incident_attachment,
    download_service_request_attachment,
    incident_details,
)
from ismp.work_notes import TicketWorkNoteView
from ismp.work_orders import (
    AssigneeListView,
    WorkOrderCompleteView,
    WorkOrderDetailView,
    WorkOrderListView,
    WorkOrderStartView,
)

from . import views

urlpatterns = [
    path(
        "departments/",
        DepartmentListView.as_view(),
        name="department-list",
    ),
    path(
        "departments/<int:pk>/image/",
        DepartmentImageView.as_view(),
        name="department-image",
    ),
    path(
        "departments/<int:pk>/",
        DepartmentDetailView.as_view(),
        name="department-detail",
    ),
    path(
        "departments/<int:pk>/assignment-method/",
        DepartmentAssignmentMethodView.as_view(),
        name="department-assignment-method",
    ),
    path(
        "service-categories/",
        ServiceCategoryListView.as_view(),
        name="service-category-list",
    ),
    path(
        "service-categories/<int:pk>/",
        ServiceCategoryDetailView.as_view(),
        name="service-category-detail",
    ),
    path(
        "service-categories/<int:category_id>/subcategories/",
        ServiceSubcategoryListView.as_view(),
        name="service-subcategory-list",
    ),
    path(
        "categories/",
        CategoryListView.as_view(),
        name="category-list",
    ),
    path(
        "categories/<int:pk>/",
        CategoryDetailView.as_view(),
        name="category-detail",
    ),
    path(
        "categories/<int:category_id>/subcategories/",
        SubcategoryListView.as_view(),
        name="subcategory-list",
    ),
    path(
        "subcategories/<int:pk>/",
        SubcategoryDetailView.as_view(),
        name="subcategory-detail",
    ),
    path(
        "campuses/",
        CampusListView.as_view(),
        name="campus-list",
    ),
    path(
        "campuses/<int:campus_id>/schools/",
        schools.CampusSchoolListView.as_view(),
        name="campus-school-list",
    ),
    path(
        "incidents/",
        IncidentSubmissionView.as_view(),
        name="incident-submit",
    ),
    path(
        "public/incidents/",
        views.PublicIncidentSubmissionView.as_view(),
        name="public-incident-submission",
    ),
    path(
    "incident-title-options/",
    IncidentTitleOptionListView.as_view(),
    name="incident-title-options",
),
    path(
        "incident-title-options/<int:pk>/",
        IncidentTitleOptionDetailView.as_view(),
        name="incident-title-option-detail",
    ),
    path(
        "incidents/history/",
        IncidentHistoryView.as_view(),
        name="incident-history",
    ),
    path(
        "incidents/<str:ticket_number>/",
        incident_details,
        name="incident-details",
    ),
    path(
        "incident-attachments/<int:attachment_id>/download/",
        download_incident_attachment,
        name="incident-attachment-download",
    ),
    path(
        "service-title-options/",
        ServiceTitleOptionListView.as_view(),
        name="service-title-options",
    ),
    path(
        "service-title-options/<int:pk>/",
        ServiceTitleOptionDetailView.as_view(),
        name="service-title-option-detail",
    ),
    path(
        "service-subcategories/<int:pk>/",
        ServiceSubcategoryDetailView.as_view(),
        name="service-subcategory-detail",
    ),
    path(
        "service-request-attachments/<int:attachment_id>/download/",
        download_service_request_attachment,
        name="service-request-attachment-download",
    ),
    path(
        "geocode/reverse/",
        views.reverse_geocode_view,
        name="reverse-geocode",
    ),
    path(
        "attachments/rules/",
        views.attachment_rules_view,
        name="attachment-rules",
    ),
    path(
        "tickets/track/<str:ticket_number>/",
        views.track_ticket,
        name="track-ticket",
    ),
    path(
        "tickets/<str:ticket_number>/progress/",
        TicketProgressDetailsView.as_view(),
        name="ticket-progress-details",
    ),
    path(
        "tickets/<str:ticket_number>/updates/",
        TicketUpdatesView.as_view(),
        name="ticket-updates",
    ),
    path(
        "tickets/<str:ticket_number>/confirm/",
        RequesterTicketConfirmView.as_view(),
        name="ticket-confirm",
    ),
    path(
        "tickets/<str:ticket_number>/feedback/",
        TicketFeedbackView.as_view(),
        name="ticket-feedback",
    ),
    path(
        "feedback/link/<str:token>/",
        FeedbackLinkView.as_view(),
        name="feedback-link",
    ),
    path(
        "feedback/link/<str:token>/confirm/",
        FeedbackLinkConfirmView.as_view(),
        name="feedback-link-confirm",
    ),
    path(
        "feedback/link/<str:token>/reopen/",
        FeedbackLinkReopenView.as_view(),
        name="feedback-link-reopen",
    ),
    path(
        "reports/feedback/",
        FeedbackSummaryView.as_view(),
        name="feedback-summary",
    ),
    path(
        "tickets/<str:ticket_number>/reopen/",
        RequesterTicketReopenView.as_view(),
        name="ticket-reopen",
    ),
    path(
        "tickets/<str:ticket_number>/attachments/",
        TicketAttachmentListUploadView.as_view(),
        name="ticket-attachments",
    ),
    path(
        "tickets/<str:ticket_number>/attachments/<int:attachment_id>/download-link/",
        TicketAttachmentDownloadLinkView.as_view(),
        name="ticket-attachment-download-link",
    ),
    path(
        "ticket-attachments/download/<str:token>/",
        TicketAttachmentDownloadView.as_view(),
        name="ticket-attachment-download",
    ),
    path(
        "services/",
        views.create_service,
        name="create-service",
    ),
    path(
        "services/<int:pk>/",
        views.ServiceDetailView.as_view(),
        name="service-details",
    ),
    path(
        "help/<str:key>/",
        views.help_info,
        name="help-info",
    ),
    path(
        "help/",
        views.help_content_list,
        name="help-content-list",
    ),
    path(
    "services/<str:ticket_number>/",
    views.service_request_details,
    name="service-request-details",
    ),

    path(
        "service-requests/",
        views.ServiceRequestHistoryView.as_view(),
        name="service-request-history",
    ),

    path(
        "service-requests/<str:ticket_number>/",
        views.service_request_history_details,
        name="service-request-history-details",
    ),
    path(
        "faqs/",
        views.department_faqs,
        name="department-faqs",
    ),
    path(
        "faq-admin/",
        views.DepartmentFaqAdminListCreateView.as_view(),
        name="department-faq-admin-list",
    ),
    path(
        "faq-admin/<int:pk>/",
        views.DepartmentFaqAdminDetailView.as_view(),
        name="department-faq-admin-detail",
    ),
    path(
        "faqs/popular/",
        views.GeneralFaqListView.as_view(),
        name="general-faq-list",
    ),
    path(
        "departments/<int:pk>/services/",
        views.DepartmentServiceCreateView.as_view(),
        name="department-service-create",
    ),
    path(
        "departments/popular/",
        views.PopularDepartmentListView.as_view(),
        name="popular-department-list",
    ),
    path(
        "departments/<int:pk>/subcategories/",
        views.DepartmentSubcategoryListView.as_view(),
        name="department-subcategory-list",
    ),
    path(
        "profile/",
        views.ProfileView.as_view(),
        name="profile-detail",
    ),
    path(
        "profile/settings/",
        views.ProfileSettingsView.as_view(),
        name="profile-settings",
    ),
    path(
        "profile/password/",
        views.ProfilePasswordView.as_view(),
        name="profile-password",
    ),
    path(
        "profile/sessions/",
        views.ProfileSessionListView.as_view(),
        name="profile-session-list",
    ),
    path(
        "profile/sessions/<int:pk>/",
        views.ProfileSessionRevokeView.as_view(),
        name="profile-session-revoke",
    ),
    path(
        "notifications/",
        views.NotificationListView.as_view(),
        name="notification-list",
    ),
    path(
        "notifications/read-all/",
        views.NotificationReadAllView.as_view(),
        name="notification-read-all",
    ),
    path(
        "notifications/clear/",
        views.NotificationClearView.as_view(),
        name="notification-clear",
    ),
    path(
        "notifications/<int:pk>/read/",
        views.NotificationReadView.as_view(),
        name="notification-read",
    ),
    path(
        "app-info/",
        views.AppInfoView.as_view(),
        name="app-info",
    ),
    path(
        "tickets/",
        views.MyTicketListView.as_view(),
        name="my-ticket-list",
    ),
    path(
        "tickets/bin/",
        views.BinTicketListView.as_view(),
        name="bin-ticket-list",
    ),
    path(
        "tickets/<str:ticket_number>/<str:action>/",
        views.TicketBinActionView.as_view(),
        name="ticket-bin-action",
    ),
    path(
        "routing-rules/",
        views.RoutingRuleListView.as_view(),
        name="routing-rule-list",
    ),
    path(
        "routing-rules/<int:pk>/",
        views.RoutingRuleDetailView.as_view(),
        name="routing-rule-detail",
    ),
    path(
        "sla-targets/",
        views.SLATargetListView.as_view(),
        name="sla-target-list",
    ),
    path(
        "sla-targets/<int:pk>/",
        views.SLATargetDetailView.as_view(),
        name="sla-target-detail",
    ),
    path(
        "sla-config/", 
        SlaConfigView.as_view(), 
        name="sla-config"),
    path(
        "sla-config/default-targets/",
        SlaDefaultTargetsView.as_view(),
        name="sla-config-default-targets",
    ),
    path(
        "sla-config/working-hours/",
        SlaWorkingHoursView.as_view(),
        name="sla-config-working-hours",
    ),
    path(
        "sla-config/holidays/",
        SlaHolidayListView.as_view(),
        name="sla-config-holidays",
    ),
    path(
        "sla-config/holidays/<int:pk>/",
        SlaHolidayDetailView.as_view(),
        name="sla-config-holiday-detail",
    ),
    path(
        "team-workload/",
        TeamWorkloadView.as_view(),
        name="team-workload",
    ),
    path(
        "team-workload/tickets/",
        TeamWorkloadMetricTicketsView.as_view(),
        name="team-workload-tickets",
    ),
    path(
        "team-workload/officers/<int:user_id>/tickets/",
        TeamWorkloadTicketsView.as_view(),
        name="team-workload-officer-tickets",
    ),
    path(
        "technician/queue/",
        CampusQueueView.as_view(),
        name="campus-queue"),
        path(
        "technician/tickets/<str:ticket_number>/escalate/",
        EscalateTicketView.as_view(),
        name="ticket-escalate",
    ),
    path(
        "technician/queue/summary/",
        QueueSummaryView.as_view(),
        name="campus-queue-summary",
    ),
    path(
       "technician/tickets/search/",
       TicketSearchView.as_view(),
       name="ticket-search",
   ),
    path(
        "technician/tickets/export/", 
        TicketExportView.as_view(), 
        name="ticket-export"),
    path(
        "technician/tickets/<str:ticket_number>/status/",
        TicketStatusUpdateView.as_view(),
        name="ticket-status-update",
    ),
    path("overview/", OverviewView.as_view(), name="overview"),
    path("reports/operations/", OperationsReportView.as_view(), name="operations-report"),
    path("work-orders/", WorkOrderListView.as_view(), name="work-order-list"),
    path("work-orders/assignees/", AssigneeListView.as_view(), name="work-order-assignees"),
    path("work-orders/<int:pk>/", WorkOrderDetailView.as_view(), name="work-order-detail"),
    path("work-orders/<int:pk>/start/", WorkOrderStartView.as_view(), name="work-order-start"),
    path("work-orders/<int:pk>/complete/", WorkOrderCompleteView.as_view(), name="work-order-complete"),
    path("issuance/", IssueListView.as_view(), name="issuance"),
    path("issuance/<int:pk>/return/", IssueReturnView.as_view(), name="issuance-return"),
    path("bookings/calendar/", BookingCalendarView.as_view(), name="booking-calendar"),
    path("bookings/", BookingCreateView.as_view(), name="booking-create"),
    path("bookings/<int:pk>/cancel/", BookingCancelView.as_view(), name="booking-cancel"),
    path("scheduling-rules/", SchedulingRuleListView.as_view(), name="scheduling-rules"),
    path(
        "scheduling-rules/<int:department_id>/",
        SchedulingRuleView.as_view(),
        name="scheduling-rule",
    ),
    path("resources/availability/", AvailabilityView.as_view(), name="resource-availability"),
    path("resources/", ResourceListView.as_view(), name="resource-list"),
    path("resources/<int:pk>/", ResourceDetailView.as_view(), name="resource-detail"),
    path(
        "resources/<int:pk>/adjust/",
        ResourceAdjustView.as_view(),
        name="resource-adjust",
    ),
    path(
        "resources/<int:pk>/retire/",
        ResourceRetireView.as_view(),
        name="resource-retire",
    ),
    path(
        "technician/tickets/<str:ticket_number>/lifecycle/",
        RequestLifecycleView.as_view(),
        name="ticket-lifecycle",
    ),
    path(
        "technician/tickets/<str:ticket_number>/resource-options/",
        RequestResourceOptionsView.as_view(),
        name="ticket-resource-options",
    ),
    path(
        "technician/tickets/<str:ticket_number>/review/",
        RequestReviewView.as_view(),
        name="ticket-review",
    ),
    path(
        "technician/tickets/<str:ticket_number>/assign-to-me/",
        SelfAssignTicketView.as_view(),
        name="ticket-self-assign",
    ),
    path(
        "technician/tickets/<str:ticket_number>/accept/",
        AcceptTicketView.as_view(),
        name="ticket-accept",
    ),
    path(
        "technician/tickets/<str:ticket_number>/eligible-technicians/",
        EligibleTechniciansView.as_view(),
        name="ticket-eligible-technicians",
    ),
    path(
        "technician/tickets/<str:ticket_number>/reassign/",
        ReassignTicketView.as_view(),
        name="ticket-reassign",
    ),
    path(
        "technician/tickets/<str:ticket_number>/priority/",
        TicketPriorityChangeView.as_view(),
        name="ticket-priority-update",
    ),
    path(
        "technician/tickets/<str:ticket_number>/transfer/",
        TicketTransferView.as_view(),
        name="ticket-transfer",
    ),
    path(
        "technician/tickets/<str:ticket_number>/details/",
        TicketDetailsView.as_view(),
        name="ticket-details",
    ),
    path(
        "technician/tickets/<str:ticket_number>/notes/",
        TicketWorkNoteView.as_view(),
        name="technician-ticket-notes",
    ),
    path(
        "technician/tickets/<str:ticket_number>/requisitions/",
        TicketRequisitionView.as_view(),
        name="technician-ticket-requisitions",
    ),
    path(
        "technician/requisitions/pending/",
        PendingRequisitionQueueView.as_view(),
        name="pending-requisition-queue",
    ),
    path(
        "technician/requisitions/<int:pk>/decision/",
        RequisitionDecisionView.as_view(),
        name="requisition-decision",
    ),
    path(
        "technician/sla-escalations/",
        SlaEscalationQueueView.as_view(),
        name="sla-escalation-queue",
    ),
    path(
        "technician/sla-escalations/service-requests/",
        service_escalation_api.ServiceEscalationQueueView.as_view(),
        name="service-escalation-list",
    ),
    path(
        "technician/sla-escalations/service-requests/<int:pk>/acknowledge/",
        service_escalation_api.ServiceEscalationAcknowledgeView.as_view(),
        name="service-escalation-acknowledge",
    ),
     path(
        "technician/availability/",
        ResolverAvailabilityView.as_view(),
        name="resolver-availability",
    ),
    path(
        "technician/sla-escalations/<int:pk>/acknowledge/",
        SlaEscalationAcknowledgeView.as_view(),
        name="sla-escalation-acknowledge",
    ),
    path("procurement/capital/", CapitalRequisitionListView.as_view(), name="capital-requisition-list"),
    path("rcas/", RcaListCreateView.as_view(), name="rca-list"),
    path("rcas/<int:pk>/", RcaDetailView.as_view(), name="rca-detail"),
    path("rcas/<int:pk>/submit/", RcaSubmitView.as_view(), name="rca-submit"),
    path("rcas/<int:pk>/sign-off/", RcaSignOffView.as_view(), name="rca-sign-off"),
    path("rcas/<int:pk>/return/", RcaReturnView.as_view(), name="rca-return"),
    path("reports/executive/", ExecutiveReportView.as_view(), name="executive-report"),
    path(
        "reports/department/",
        DepartmentReportView.as_view(),
        name="department-report",
    ),
    path("audit-log/", AuditLogListView.as_view(), name="audit-log-list"),
    path(
        "audit-log/actions/",
        AuditLogActionsView.as_view(),
        name="audit-log-actions",
    ),
        path(
        "audit-log/actors/",
        AuditLogActorsView.as_view(),
        name="audit-log-actors",
    ),
    path(
        "audit-log/<int:pk>/",
        AuditLogDetailView.as_view(),
        name="audit-log-detail",
    ),
    path("auth/token/", SsoTokenExchangeView.as_view(), name="sso-token-exchange"),
    path("auth/session/", SsoSessionView.as_view(), name="sso-session"),
    path("auth/logout/", SsoLogoutView.as_view(), name="sso-logout"),
    path("auth/demo-login/", DemoLoginView.as_view(), name="demo-login"),
    # The role/placement the browser is working as. Inert while
    # ISMP_PLACEMENTS_ENABLED is off, which is how the rollout starts.
    path("auth/context/", RoleContextView.as_view(), name="role-context"),
    # The same engine as an account's own switch: PUT sets the context and
    # answers with it, and a role or place the account does not hold is a 403
    # rather than the 409 "not set up yet" the bootstrap uses.
    path("me/context/", MeContextView.as_view(), name="me-context"),
    # Where an Administrator records who holds what, and which department
    # actually runs on which campus or in which school. These answer while the
    # flag is off, so the data can be entered before the switch is thrown.
    path(
        "admin/placements/",
        placement_api.PlacementAdminView.as_view(),
        name="admin-placements"),
    path(
        "admin/grants/",
        placement_api.GrantAdminView.as_view(),
        name="admin-grants"),
    path(
        "admin/offerings/",
        placement_api.OfferingAdminView.as_view(),
        name="admin-offerings"),
    path(
        "operations/incidents/dashboard/",
        eid_api.IncidentDashboardView.as_view(),
        name="eid-incident-dashboard"),
    path(
        "operations/service-requests/dashboard/",
        eid_api.ServiceRequestDashboardView.as_view(),
        name="eid-service-dashboard"),
    path(
        "operations/incidents/",
        eid_api.IncidentListView.as_view(),
        name="eid-incident-list"),
    path(
        "operations/service-requests/",
        eid_api.ServiceRequestListView.as_view(),
        name="eid-service-list"),
    path(
        "operations/work-orders/",
        eid_api.WorkOrderListView.as_view(),
        name="eid-work-order-list"),
    path("certificates/", CertificateListView.as_view(), name="certificate-list"),
    path(
        "certificates/<str:certificate_no>/",
        CertificateDetailView.as_view(),
        name="certificate-detail",
    ),
    path(
        "operations/executive-report/",
        eid_api.ExecutiveReportEidView.as_view(),
        name="eid-executive-report",
    ),
    path(
        "certificates/<str:certificate_no>/work-done/",
        CertificateWorkDoneView.as_view(),
        name="certificate-work-done",
    ),
    path(
        "certificates/<str:certificate_no>/sign/",
        CertificateSignView.as_view(),
        name="certificate-sign",
    ),
    path(
        "certificates/<str:certificate_no>/public/",
        CertificatePublicToggleView.as_view(),
        name="certificate-public",
    ),
    path(
        "certificates/<str:certificate_no>/signatures/<str:role>/image/",
        CertificateSignatureImageView.as_view(),
        name="certificate-signature-image",
    ),
    path(
        "certificates/<str:certificate_no>/pdf/",
        CertificatePdfView.as_view(),
        name="certificate-pdf",
    ),
    path(
        "public/certificates/<str:token>/",
        PublicCertificateView.as_view(),
        name="public-certificate",
    ),
    path(
        "public/certificates/<str:token>/photos/",
        PublicCertificatePhotosView.as_view(),
        name="public-certificate-photos",
    ),
    path(
        "public/certificates/<str:token>/photos/<int:index>/",
        PublicCertificatePhotoView.as_view(),
        name="public-certificate-photo",
    ),
    path(
        "public/certificates/<str:token>/signatures/<str:role>/image/",
        PublicCertificateSignatureImageView.as_view(),
        name="public-certificate-signature-image",
    ),
]
