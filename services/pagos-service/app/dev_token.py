"""Genera un JWT de DESARROLLO (HS256) para probar la API mientras no exista el BFF emisor.

    docker-compose exec pagos-service python -m app.dev_token --sub cliente-1 --roles cliente
    docker-compose exec pagos-service python -m app.dev_token --sub root --roles admin
"""

import argparse  # Argumentos de línea de comandos
import sys  # sys.stderr para mensajes de error
import time  # Hora actual en segundos

import jwt  # PyJWT

from .config import get_settings  # Configuración JWT


def main() -> int:  # Punto de entrada; devuelve el código de salida
    parser = argparse.ArgumentParser(description="JWT de desarrollo (HS256)")  # Define el CLI
    parser.add_argument("--sub", default="cliente-demo")  # Sujeto
    parser.add_argument("--roles", default="cliente", help="lista separada por comas: cliente,admin,operador")  # Roles
    parser.add_argument("--ttl-min", type=int, default=60)  # Vigencia en minutos
    args = parser.parse_args()  # Lee argumentos

    s = get_settings()  # Configuración
    if s.environment.lower() in {"prod", "production"}:  # Protección de producción
        print("Generar tokens manualmente está deshabilitado en producción.", file=sys.stderr)  # Aviso
        return 1  # Falla

    ahora = int(time.time())  # Instante actual
    claims = {  # Claims del token
        "sub": args.sub,  # Sujeto
        "roles": [r.strip() for r in args.roles.split(",") if r.strip()],  # Lista de roles
        "iat": ahora,  # Emitido ahora
        "exp": ahora + args.ttl_min * 60,  # Caduca tras ttl-min
    }  # Fin de claims
    if s.jwt_issuer:  # Si el servicio exige emisor
        claims["iss"] = s.jwt_issuer  # Se incluye
    if s.jwt_audience:  # Si exige audiencia
        claims["aud"] = s.jwt_audience  # Se incluye
    print(jwt.encode(claims, s.jwt_secret, algorithm="HS256"))  # Imprime el token firmado
    return 0  # Éxito


if __name__ == "__main__":  # Ejecución como script
    raise SystemExit(main())  # Sale con el código devuelto
