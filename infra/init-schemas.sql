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

-- =============================================================================
-- Tienda virtual: tablas de catalogo_schema (idempotentes).
-- catalogo-service también las crea al arrancar con CREATE TABLE IF NOT EXISTS
-- (SQLAlchemy create_all bajo advisory lock), de modo que un volumen pgdata YA existente
-- no necesita recrearse: este bloque solo se ejecuta en una base nueva.
-- Se crean con SET ROLE para que el propietario sea catalogo_user (igual que si las creara el servicio).
-- Debe mantenerse alineado con services/catalogo-service/app/models.py.
-- =============================================================================
SET ROLE catalogo_user;

CREATE TABLE IF NOT EXISTS catalogo_schema.productos (
    id             uuid PRIMARY KEY,
    sku            varchar(40)   NOT NULL,
    nombre         varchar(200)  NOT NULL,
    descripcion    text          NOT NULL DEFAULT '',
    categoria      varchar(20)   NOT NULL,
    precio_cop     numeric(14,2) NOT NULL,
    stock          integer       NOT NULL DEFAULT 0,
    imagen_url     varchar(500),
    activo         boolean       NOT NULL DEFAULT true,
    creado_en      timestamptz   NOT NULL DEFAULT now(),
    actualizado_en timestamptz   NOT NULL DEFAULT now(),
    CONSTRAINT uq_productos_sku UNIQUE (sku),
    CONSTRAINT ck_productos_stock_no_negativo CHECK (stock >= 0),
    CONSTRAINT ck_productos_precio_positivo CHECK (precio_cop > 0),
    CONSTRAINT ck_productos_categoria_valida CHECK (categoria IN ('cosmeticos','peluches'))
);
CREATE INDEX IF NOT EXISTS ix_productos_nombre    ON catalogo_schema.productos (nombre);
CREATE INDEX IF NOT EXISTS ix_productos_categoria ON catalogo_schema.productos (categoria);

CREATE TABLE IF NOT EXISTS catalogo_schema.movimientos_inventario (
    id               uuid PRIMARY KEY,
    producto_id      uuid        NOT NULL REFERENCES catalogo_schema.productos (id) ON DELETE CASCADE,
    tipo             varchar(12) NOT NULL,
    cantidad         integer     NOT NULL,
    referencia       varchar(120) NOT NULL,
    stock_resultante integer     NOT NULL,
    creado_en        timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT uq_movimientos_inventario_producto_referencia_tipo UNIQUE (producto_id, referencia, tipo),
    CONSTRAINT ck_movimientos_inventario_cantidad_positiva CHECK (cantidad > 0),
    CONSTRAINT ck_movimientos_inventario_tipo_valido CHECK (tipo IN ('RESERVA','LIBERACION','AJUSTE'))
);
CREATE INDEX IF NOT EXISTS ix_movimientos_inventario_producto_id ON catalogo_schema.movimientos_inventario (producto_id);

RESET ROLE;
