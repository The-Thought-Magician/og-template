import type { Role } from "./api";

export const ROLES: Role[] = ["owner", "member", "viewer"];
export const roleName = (role: Role) => role[0].toUpperCase() + role.slice(1);
