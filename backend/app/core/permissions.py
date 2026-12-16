"""Permission catalogue and default roles."""
PERMISSIONS: dict[str, str] = {
    "dashboard.view": "View dashboards and analytics",
    "transactions.view": "Search and view transactions",
    "transactions.export": "Export transaction results to CSV",
    "exceptions.view": "View exceptions",
    "exceptions.review": "Review exceptions (non-adverse outcomes)",
    "exceptions.finalize": "Record adverse findings (substantiated policy breach) and substantiated losses",
    "rules.manage": "Create and edit exception rules",
    "pos.import": "Upload and run POS imports",
    "integrations.manage": "Configure POS integrations and webhooks",
    "cameras.view": "View camera list and health",
    "cameras.manage": "Register and configure cameras and register mappings",
    "video.view": "View live and recorded video",
    "video.export": "Export video clips",
    "investigations.view": "View investigations",
    "investigations.manage": "Create and manage investigations and evidence",
    "analytics.view": "View on-premises video analytics (counts, queues, detections)",
    "analytics.manage": "Enable analytics on cameras, draw zones and review detections",
    "reports.view": "View reports",
    "reports.manage": "Manage report schedules",
    "locations.manage": "Manage locations and registers",
    "users.manage": "Manage users, roles and location access",
    "audit.view": "View audit logs",
    "settings.manage": "Manage organisation settings and retention",
    "demo.manage": "Reset the demonstration environment",
}

_ALL = set(PERMISSIONS)
DEFAULT_ROLES: dict[str, tuple[str, set[str]]] = {
    "owner": ("Organisation owner / administrator", _ALL),
    "lp_manager": ("Loss prevention / area manager", _ALL - {"users.manage", "settings.manage", "demo.manage"}),
    "store_manager": ("Store manager", {
        "dashboard.view", "transactions.view", "transactions.export", "exceptions.view", "exceptions.review",
        "cameras.view", "video.view", "investigations.view", "investigations.manage", "reports.view", "pos.import",
        "analytics.view"}),
    "viewer": ("Read-only viewer", {"dashboard.view", "transactions.view", "exceptions.view", "cameras.view", "reports.view"}),
}
