\getenv db WCS_DB_NAME
\getenv role WCS_DB_USER
\getenv password WCS_DB_PASSWORD

SELECT pg_advisory_lock(hashtext('wcs-baseboard postgres bootstrap'));

CREATE FUNCTION pg_temp.ensure_login(db text, role_name text, secret text)
RETURNS void LANGUAGE plpgsql AS $$
BEGIN
    IF role_name = 'postgres' OR db IN ('postgres', 'template0', 'template1') THEN
        RAISE EXCEPTION 'Choose a dedicated application role and database';
    END IF;
    IF EXISTS (SELECT FROM pg_database WHERE datname = db AND pg_get_userbyid(datdba) <> role_name) THEN
        RAISE EXCEPTION 'An existing database has a different owner';
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = role_name) THEN
        IF EXISTS (SELECT FROM pg_roles WHERE rolname = role_name AND (rolsuper OR NOT rolcanlogin)) THEN
            RAISE EXCEPTION 'The existing role must be an application login';
        END IF;
        EXECUTE format('ALTER ROLE %I PASSWORD %L', role_name, secret);
    ELSE
        EXECUTE format('CREATE ROLE %I LOGIN PASSWORD %L', role_name, secret);
    END IF;
END
$$;

SELECT pg_temp.ensure_login(:'db', :'role', :'password');
SELECT format('CREATE DATABASE %I OWNER %I', :'db', :'role')
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'db')
\gexec
