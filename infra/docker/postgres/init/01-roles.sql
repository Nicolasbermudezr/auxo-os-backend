-- Roles de base de datos con menor privilegio (ver docs/02-arquitectura.md §3.3).
-- Las contraseñas reales las fija el operador desde AWS Secrets Manager; aquí se crean sin login
-- utilizable y el entorno local las sobrescribe en 02-local.sh.

CREATE ROLE auxo_owner LOGIN;     -- DDL: solo la tarea de migraciones
CREATE ROLE auxo_app LOGIN;       -- DML de la aplicación, sin DDL
CREATE ROLE auxo_readonly LOGIN;  -- Reportes y auditoría

CREATE DATABASE auxo OWNER auxo_owner;
\connect auxo
CREATE EXTENSION IF NOT EXISTS pgaudit;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO auxo_app, auxo_readonly;

-- Privilegios por defecto sobre las tablas que cree el propietario en las migraciones.
ALTER DEFAULT PRIVILEGES FOR ROLE auxo_owner IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO auxo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE auxo_owner IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO auxo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE auxo_owner IN SCHEMA public
  GRANT SELECT ON TABLES TO auxo_readonly;
