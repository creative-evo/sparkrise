-- SparkRise: database-only initialization. No credentials or runtime grants.
-- Existing installations are not changed by this image init file.
-- Runtime principals require an approved DbPermissionManifestV1 (25 sec.25),
-- private host constraints, REQUIRE SSL, and an out-of-repository Secret.
-- Validate the plan with backend/tools/bootstrap/runtime_principals.py.
-- Do NOT execute historical db/grants SQL as a production permission manifest.
CREATE DATABASE IF NOT EXISTS `sparkrise`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
