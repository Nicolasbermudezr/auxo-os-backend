"""La auditoría es append-only a nivel de base de datos.

Un trigger rechaza UPDATE y DELETE fila a fila sobre audit_auditevent, sin importar el rol.
Además, si existe el rol auxo_app, se le retiran UPDATE, DELETE y TRUNCATE (segunda barrera).
TRUNCATE no se bloquea por trigger: solo el propietario (migraciones) podría ejecutarlo, y ese
rol podría igualmente eliminar triggers; el control para él es pgaudit + revisión de migraciones.
"""

from django.db import migrations

FORWARD = """
CREATE OR REPLACE FUNCTION audit_reject_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'audit_auditevent es de solo inserción (operación % rechazada)', TG_OP
    USING ERRCODE = 'insufficient_privilege';
END;
$$;

CREATE TRIGGER audit_no_update_delete
  BEFORE UPDATE OR DELETE ON audit_auditevent
  FOR EACH ROW EXECUTE FUNCTION audit_reject_mutation();

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'auxo_app') THEN
    REVOKE UPDATE, DELETE, TRUNCATE ON audit_auditevent FROM auxo_app;
  END IF;
END;
$$;
"""

REVERSE = """
DROP TRIGGER IF EXISTS audit_no_update_delete ON audit_auditevent;
DROP FUNCTION IF EXISTS audit_reject_mutation();
"""


class Migration(migrations.Migration):
    dependencies = [("audit", "0001_initial")]
    operations = [migrations.RunSQL(FORWARD, REVERSE)]
