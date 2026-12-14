"""URL configuration for the School Admin Portal.

All views require the ADMIN role via RoleRequiredMixin.
"""

from django.urls import path

from school_admin.views import (
    DashboardView,
    StudentListView,
    StudentCreateView,
    StudentDetailView,
    StudentEditView,
    StudentDeleteView,
    StudentChangeClassView,
    StudentPasswordChangeView,
    StudentGuardianCreateView,
    StudentGuardianLinkDeleteView,
    StudentGuardianUpdateView,
    StaffListView,
    StaffCreateView,
    StaffEditView,
    StaffToggleActiveView,
    StaffDeleteView,
    ParentListView,
    ClassListView,
    ClassCreateView,
    ClassEditView,
    ClassDeleteView,
    ClassDetailView,
    ClassSubjectAddView,
    ClassSubjectCreateView,
    ClassSubjectRemoveView,
    ClassSubjectBulkAddView,
    ClassSubjectUpdateView,
    ClassSubjectCopyView,
    SubjectListView,
    SubjectCreateView,
    SubjectEditView,
    SubjectDeleteView,
    TeacherAssignmentListView,
    AssignmentDeleteView,
    AssignmentAddView,
    AssignmentClearView,
    AssignmentSubjectsPartialView,
    ScoreAdminView,
    PayGradeListView,
    AllowanceDeductionListView,
    PayrollRunListView,
    PayrollRunDetailView,
    GeneratePayrollView,
    RecordDisbursementView,
    PublishResultsView,
    ResultReviewView,
    SessionListView,
    SessionCreateView,
    SessionSetCurrentView,
    TermSetCurrentView,
    ProgressionConfigurationView,
    SessionPreparationCreateView,
    SessionPreparationStartView,
    SessionPreparationDetailView,
    PreparationScheduleUpdateView,
    PreparationOfferingsUpdateView,
    PreparationProgressionUpdateView,
    PreparationGenerateView,
    PreparationMovementUpdateView,
    PreparationConfirmView,
    SchoolSettingsView,
    NotificationLogView,
    CredentialSlipView,
    CredentialBatchView,
    CredentialBatchPrintView,
    CredentialSingleResetView,
    CredentialMemberConfirmView,
    StudentSearchAPIView,
    StaffSearchAPIView,
    TeacherSearchAPIView,
    MemberSearchAPIView,
    GuardianSearchAPIView,
    InvoiceSearchAPIView,
    ClassSearchAPIView,
    SubjectSearchAPIView,
    NotificationSearchAPIView,
    EnrollmentSearchAPIView,
)
from school_admin.views.fee_categories import (
    FeeCategoryListView,
    FeeCategoryCreateView,
    FeeCategoryEditView,
    FeeCategoryDeleteView,
)
from school_admin.views.fee_pricing import (
    FeePricingListView,
    FeePricingCreateView,
    FeePricingEditView,
    FeePricingDeleteView,
    FeePricingBulkCopyView,
    FeePricingPromoteView,
)
from school_admin.views.invoices import (
    InvoiceListView,
    InvoiceDetailView,
    GenerateInvoicesView,
    OutstandingFeesReportView,
    PendingTransfersView,
    PendingTransferConfirmView,
    PendingTransferRejectView,
    PaymentEditView,
    PaymentDeleteView,
    StudentRecordPaymentView,
)
from inventory.views import (
    AdminItemListView,
    AdminItemCreateView,
    AdminItemEditView,
    AdminItemDeleteView,
    AdminProcurementCreateView,
    AdminStockRemovalView,
    AdminTransactionListView,
    AdminLowStockView,
)

app_name = "school_admin"

urlpatterns = [
    # Dashboard
    path("", DashboardView.as_view(), name="dashboard"),
    # Students
    path("students/", StudentListView.as_view(), name="student_list"),
    path("api/students/", StudentSearchAPIView.as_view(), name="student_search_api"),
    path("api/staff/", StaffSearchAPIView.as_view(), name="staff_search_api"),
    path("api/teachers/", TeacherSearchAPIView.as_view(), name="teacher_search_api"),
    path("api/members/", MemberSearchAPIView.as_view(), name="member_search_api"),
    path("api/invoices/", InvoiceSearchAPIView.as_view(), name="invoice_search_api"),
    path("api/classes/", ClassSearchAPIView.as_view(), name="class_search_api"),
    path("api/subjects/", SubjectSearchAPIView.as_view(), name="subject_search_api"),
    path(
        "api/notifications/",
        NotificationSearchAPIView.as_view(),
        name="notification_search_api",
    ),
    path(
        "api/enrollments/",
        EnrollmentSearchAPIView.as_view(),
        name="enrollment_search_api",
    ),
    path("api/guardians/", GuardianSearchAPIView.as_view(), name="guardian_search_api"),
    path("students/new/", StudentCreateView.as_view(), name="student_create"),
    path("students/<int:pk>/", StudentDetailView.as_view(), name="student_detail"),
    path("students/<int:pk>/edit/", StudentEditView.as_view(), name="student_edit"),
    path(
        "students/<int:pk>/delete/", StudentDeleteView.as_view(), name="student_delete"
    ),
    path(
        "students/<int:pk>/change-password/",
        StudentPasswordChangeView.as_view(),
        name="student_password_change",
    ),
    path(
        "students/<int:pk>/change-class/",
        StudentChangeClassView.as_view(),
        name="student_change_class",
    ),
    path(
        "students/<int:pk>/add-guardian/",
        StudentGuardianCreateView.as_view(),
        name="student_add_guardian",
    ),
    path(
        "students/guardian/<int:pk>/edit/",
        StudentGuardianUpdateView.as_view(),
        name="student_edit_guardian",
    ),
    path(
        "students/guardian/<int:pk>/delete/",
        StudentGuardianLinkDeleteView.as_view(),
        name="student_delete_guardian",
    ),
    # Staff
    path("staff/", StaffListView.as_view(), name="staff_list"),
    path("parents/", ParentListView.as_view(), name="parent_list"),
    path("staff/new/", StaffCreateView.as_view(), name="staff_create"),
    path("staff/<int:pk>/edit/", StaffEditView.as_view(), name="staff_edit"),
    path(
        "staff/<int:pk>/toggle-active/",
        StaffToggleActiveView.as_view(),
        name="staff_toggle_active",
    ),
    path("staff/<int:pk>/delete/", StaffDeleteView.as_view(), name="staff_delete"),
    # Academics
    path("subjects/", SubjectListView.as_view(), name="subject_list"),
    path("subjects/new/", SubjectCreateView.as_view(), name="subject_create"),
    path("subjects/<int:pk>/edit/", SubjectEditView.as_view(), name="subject_edit"),
    path(
        "subjects/<int:pk>/delete/", SubjectDeleteView.as_view(), name="subject_delete"
    ),
    path("assignments/", TeacherAssignmentListView.as_view(), name="assignment_list"),
    path(
        "assignments/delete/<int:pk>/",
        AssignmentDeleteView.as_view(),
        name="assignment_delete",
    ),
    path("assignments/add/", AssignmentAddView.as_view(), name="assignment_add"),
    path("assignments/clear/", AssignmentClearView.as_view(), name="assignment_clear"),
    path(
        "assignments/subjects/",
        AssignmentSubjectsPartialView.as_view(),
        name="assignment_subjects",
    ),
    path("scores/", ScoreAdminView.as_view(), name="score_list"),
    # Classes
    path("classes/", ClassListView.as_view(), name="class_list"),
    path("classes/new/", ClassCreateView.as_view(), name="class_create"),
    path("classes/<int:pk>/edit/", ClassEditView.as_view(), name="class_edit"),
    path("classes/<int:pk>/delete/", ClassDeleteView.as_view(), name="class_delete"),
    path("classes/<int:pk>/", ClassDetailView.as_view(), name="class_detail"),
    path(
        "classes/<int:pk>/subjects/add/",
        ClassSubjectAddView.as_view(),
        name="class_subject_add",
    ),
    path(
        "classes/<int:pk>/subjects/bulk-add/",
        ClassSubjectBulkAddView.as_view(),
        name="class_subject_bulk_add",
    ),
    path(
        "classes/<int:pk>/subjects/copy/",
        ClassSubjectCopyView.as_view(),
        name="class_subject_copy",
    ),
    path(
        "classes/<int:pk>/subjects/new/",
        ClassSubjectCreateView.as_view(),
        name="class_subject_create",
    ),
    path(
        "classes/<int:pk>/subjects/<int:class_subject_id>/update/",
        ClassSubjectUpdateView.as_view(),
        name="class_subject_update",
    ),
    path(
        "classes/<int:pk>/subjects/<int:class_subject_id>/remove/",
        ClassSubjectRemoveView.as_view(),
        name="class_subject_remove",
    ),
    path(
        "classes/progression/",
        ProgressionConfigurationView.as_view(),
        name="progression_configuration",
    ),
    # Fees & Invoices
    path("fees/categories/", FeeCategoryListView.as_view(), name="fee_category_list"),
    path(
        "fees/categories/new/",
        FeeCategoryCreateView.as_view(),
        name="fee_category_create",
    ),
    path(
        "fees/categories/<int:pk>/edit/",
        FeeCategoryEditView.as_view(),
        name="fee_category_edit",
    ),
    path(
        "fees/categories/<int:pk>/delete/",
        FeeCategoryDeleteView.as_view(),
        name="fee_category_delete",
    ),
    path("fees/", FeePricingListView.as_view(), name="fee_pricing_list"),
    path("fees/new/", FeePricingCreateView.as_view(), name="fee_pricing_create"),
    path("fees/<int:pk>/edit/", FeePricingEditView.as_view(), name="fee_pricing_edit"),
    path(
        "fees/<int:pk>/delete/",
        FeePricingDeleteView.as_view(),
        name="fee_pricing_delete",
    ),
    path(
        "fees/bulk-copy/",
        FeePricingBulkCopyView.as_view(),
        name="fee_pricing_bulk_copy",
    ),
    path("fees/promote/", FeePricingPromoteView.as_view(), name="fee_pricing_promote"),
    path(
        "fees/outstanding/",
        OutstandingFeesReportView.as_view(),
        name="outstanding_fees",
    ),
    path("fees/pending/", PendingTransfersView.as_view(), name="pending_transfers"),
    path(
        "fees/pending/<int:pk>/confirm/",
        PendingTransferConfirmView.as_view(),
        name="pending_transfer_confirm",
    ),
    path(
        "fees/pending/<int:pk>/reject/",
        PendingTransferRejectView.as_view(),
        name="pending_transfer_reject",
    ),
    path(
        "fees/payments/<int:pk>/edit/", PaymentEditView.as_view(), name="payment_edit"
    ),
    path(
        "fees/payments/<int:pk>/delete/",
        PaymentDeleteView.as_view(),
        name="payment_delete",
    ),
    path(
        "students/<int:pk>/record-payment/",
        StudentRecordPaymentView.as_view(),
        name="student_record_payment",
    ),
    path("invoices/", InvoiceListView.as_view(), name="invoice_list"),
    path(
        "invoices/generate/", GenerateInvoicesView.as_view(), name="generate_invoices"
    ),
    path("invoices/<int:pk>/", InvoiceDetailView.as_view(), name="invoice_detail"),
    # Payroll
    path("payroll/grades/", PayGradeListView.as_view(), name="pay_grade_list"),
    path(
        "payroll/allowances/",
        AllowanceDeductionListView.as_view(),
        name="allowance_list",
    ),
    path("payroll/runs/", PayrollRunListView.as_view(), name="payroll_run_list"),
    path(
        "payroll/runs/generate/", GeneratePayrollView.as_view(), name="generate_payroll"
    ),
    path(
        "payroll/runs/<int:pk>/",
        PayrollRunDetailView.as_view(),
        name="payroll_run_detail",
    ),
    path(
        "payroll/disburse/<int:payslip_id>/",
        RecordDisbursementView.as_view(),
        name="record_disbursement",
    ),
    # Results
    path("results/publish/", PublishResultsView.as_view(), name="publish_results"),
    path("results/review/", ResultReviewView.as_view(), name="review_results"),
    # Notifications
    path("notifications/", NotificationLogView.as_view(), name="notification_log"),
    # Sessions & Terms
    path("sessions/", SessionListView.as_view(), name="session_list"),
    path("sessions/new/", SessionCreateView.as_view(), name="session_create"),
    path(
        "sessions/<int:pk>/current/",
        SessionSetCurrentView.as_view(),
        name="session_set_current",
    ),
    path(
        "sessions/terms/<int:pk>/current/",
        TermSetCurrentView.as_view(),
        name="term_set_current",
    ),
    path(
        "sessions/prepare/new/",
        SessionPreparationCreateView.as_view(),
        name="session_preparation_create",
    ),
    path(
        "sessions/<int:session_pk>/prepare/",
        SessionPreparationStartView.as_view(),
        name="session_preparation_start",
    ),
    path(
        "sessions/preparations/<int:pk>/",
        SessionPreparationDetailView.as_view(),
        name="session_preparation_detail",
    ),
    path(
        "sessions/preparations/<int:pk>/schedule/",
        PreparationScheduleUpdateView.as_view(),
        name="session_preparation_schedule",
    ),
    path(
        "sessions/preparations/<int:pk>/offerings/",
        PreparationOfferingsUpdateView.as_view(),
        name="session_preparation_offerings",
    ),
    path(
        "sessions/preparations/<int:pk>/progression/",
        PreparationProgressionUpdateView.as_view(),
        name="session_preparation_progression",
    ),
    path(
        "sessions/preparations/<int:pk>/generate/",
        PreparationGenerateView.as_view(),
        name="session_preparation_generate",
    ),
    path(
        "sessions/preparations/<int:pk>/movements/<int:movement_pk>/",
        PreparationMovementUpdateView.as_view(),
        name="session_preparation_movement",
    ),
    path(
        "sessions/preparations/<int:pk>/confirm/",
        PreparationConfirmView.as_view(),
        name="session_preparation_confirm",
    ),
    # School Settings
    path("settings/", SchoolSettingsView.as_view(), name="school_settings"),
    # Credential Slips
    path(
        "credentials/user/<int:pk>/",
        CredentialSlipView.as_view(),
        name="credential_slip",
    ),
    path("credentials/batch/", CredentialBatchView.as_view(), name="credential_batch"),
    path(
        "credentials/print/",
        CredentialBatchPrintView.as_view(),
        name="credential_batch_print",
    ),
    path(
        "credentials/user/<int:pk>/reset/",
        CredentialSingleResetView.as_view(),
        name="credential_single_reset",
    ),
    path(
        "credentials/member/<int:pk>/",
        CredentialMemberConfirmView.as_view(),
        name="credential_member_confirm",
    ),
    # Inventory Management
    path("inventory/items/", AdminItemListView.as_view(), name="inventory_item_list"),
    path(
        "inventory/items/new/",
        AdminItemCreateView.as_view(),
        name="inventory_item_create",
    ),
    path(
        "inventory/items/<int:pk>/edit/",
        AdminItemEditView.as_view(),
        name="inventory_item_edit",
    ),
    path(
        "inventory/items/<int:pk>/delete/",
        AdminItemDeleteView.as_view(),
        name="inventory_item_delete",
    ),
    path(
        "inventory/procurement/",
        AdminProcurementCreateView.as_view(),
        name="inventory_procurement",
    ),
    path(
        "inventory/stock-removal/",
        AdminStockRemovalView.as_view(),
        name="inventory_stock_removal",
    ),
    path(
        "inventory/transactions/",
        AdminTransactionListView.as_view(),
        name="inventory_transactions",
    ),
    path(
        "inventory/low-stock/", AdminLowStockView.as_view(), name="inventory_low_stock"
    ),
]
