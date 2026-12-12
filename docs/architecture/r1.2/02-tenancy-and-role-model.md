# Tenant and role model

Organization is the existing tenant boundary. Workspace belongs to exactly one Organization. Both active organization membership and active workspace membership are required. New personal workspaces create PERSONAL organizations; explicitly created teams use TEAM. Existing organizations remain LEGACY rather than receiving guessed ownership semantics.

Roles are owner, admin, member and viewer. Viewer can read; member can create ordinary content and proposals; administrative actions require owner/admin policy, with existing owner-only provider guards preserved. Workspace access does not expose another user's personal connection or private conversation. Project access inherits the current workspace boundary; connection capability grants add narrower project/resource restrictions.

Membership changes are audited and soft-revoke access without destroying historical foreign keys. Current owners manage membership; grantees must belong to the same organization. Organization/workspace row locks serialize final-owner checks on PostgreSQL. Account closure must transfer team ownership first. Personal data stays retained/frozen; no irreversible erasure runs in this phase.
