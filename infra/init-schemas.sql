-- =============================================================================
-- TechCore Cloud - Inicialización de PostgreSQL (Database-per-Service)
-- Se ejecuta UNA sola vez, cuando el volumen pgdata está vacío.
-- Para re-ejecutarlo: docker compose down -v && docker compose up -d
--
-- Cada microservicio tiene:
--   * Un esquema propio (propietario = su rol).
--   * Un rol propio con search_path fijo a su esquema.
--   * Sin acceso a los esquemas de los demás (principio de mínimo privilegio).
--
-- ATENCIÓN: las contraseñas de abajo son SOLO para desarrollo local y deben
-- coincidir con las variables *_DB_PASSWORD de infra/.env.
-- =============================================================================

-- Nadie (salvo el superusuario) se conecta o crea objetos por defecto.
REVOKE ALL ON DATABASE techcore_db FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM PUBLIC;

DO $$
DECLARE
    svc RECORD;
BEGIN
    FOR svc IN
        SELECT * FROM (VALUES
            ('catalogo_user',       'catalogo_dev_pwd',       'catalogo_schema'),
            ('pedidos_user',        'pedidos_dev_pwd',        'pedidos_schema'),
            ('pagos_user',          'pagos_dev_pwd',          'pagos_schema'),
            ('notificaciones_user', 'notificaciones_dev_pwd', 'notificaciones_schema')
        ) AS t(rol, pwd, esquema)
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = svc.rol) THEN
            EXECUTE format('CREATE ROLE %I LOGIN PASSWORD %L', svc.rol, svc.pwd);
        END IF;

        EXECUTE format('GRANT CONNECT ON DATABASE techcore_db TO %I', svc.rol);
        EXECUTE format('CREATE SCHEMA IF NOT EXISTS %I AUTHORIZATION %I', svc.esquema, svc.rol);
        EXECUTE format('ALTER ROLE %I SET search_path = %I', svc.rol, svc.esquema);
    END LOOP;
END
$$;

-- Extensión para gen_random_uuid() en versiones antiguas y utilidades de texto.
-- (En PostgreSQL 16 gen_random_uuid() ya es nativo; pgcrypto es opcional.)
CREATE EXTENSION IF NOT EXISTS pgcrypto;
