import argparse  # argparse: lee argumentos de línea de comandos (--sub, --roles, --minutes)
from datetime import datetime, timedelta, timezone  # Fechas para iat/exp del token
import jwt  # PyJWT: firma el token

from app.config import get_settings  # Secreto, algoritmo, emisor y audiencia del servicio


def main() -> None:  # Punto de entrada: imprime un JWT de desarrollo por stdout
    parser = argparse.ArgumentParser(description="Genera JWT de desarrollo para catalogo-service")  # Define el CLI
    parser.add_argument("--sub", default="cliente-01")  # Sujeto (usuario) del token
    parser.add_argument("--roles", default="cliente")  # Roles separados por coma: cliente,admin,operador
    parser.add_argument("--minutes", type=int, default=60)  # Vigencia en minutos
    args = parser.parse_args()  # Lee los argumentos reales

    settings = get_settings()  # Configuración (debe coincidir con la del servicio que validará el token)
    now = datetime.now(timezone.utc)  # Instante actual en UTC
    roles = [r.strip() for r in args.roles.split(",") if r.strip()]  # "admin, operador" -> ["admin", "operador"]
    payload = {  # Claims del token
        "sub": args.sub,  # Quién es
        "roles": roles,  # Qué roles tiene
        "iss": settings.jwt_issuer,  # Emisor esperado por el servicio
        "aud": settings.jwt_audience,  # Audiencia esperada por el servicio
        "iat": int(now.timestamp()),  # Emitido ahora
        "exp": int((now + timedelta(minutes=args.minutes)).timestamp()),  # Caduca tras --minutes
    }  # Fin de claims
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)  # Firma con el secreto compartido
    print(token)  # Entrega el token para copiarlo a "Authorization: Bearer ..."


if __name__ == "__main__":  # Solo se ejecuta al lanzar el módulo como script
    main()  # Corre el generador
