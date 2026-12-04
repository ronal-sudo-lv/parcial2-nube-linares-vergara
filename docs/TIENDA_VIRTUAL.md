# Tienda virtual — arranque y prueba del flujo completo

```bash
cd infra && cp .env.example .env        # edita secretos/llaves; PAYMENT_PROVIDER=simulador para probar sin dinero
mkdir -p ../frontend/img/uploads && chmod 777 ../frontend/img/uploads
docker-compose up -d --build
docker-compose ps                        # 7 contenedores healthy (+ frontend)
curl -s localhost:8001/productos | head -c 400
```
1. Abre http://localhost:8080 → ve los productos → agrega al carrito → Pagar → botón «Pagar (prueba)».
2. Trazas: http://localhost:16686 (Jaeger).
3. WhatsApp (simulado, define `WHATSAPP_VERIFY_TOKEN=miToken` y `WHATSAPP_ADMIN_PHONE=573001112233` en `.env`, luego `docker-compose up -d notificaciones-ops-service`):
```bash
curl "localhost:8004/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=miToken&hub.challenge=123"
curl -X POST localhost:8004/webhooks/whatsapp -H 'Content-Type: application/json' -d '{"entry":[{"changes":[{"value":{"messages":[{"id":"wamid.1","from":"573001112233","type":"text","text":{"body":"precio COS-001 35000"}}]}}]}]}'
# responde con el código propuesto; confirma con:  CONFIRMAR <codigo>
```
Webhook real: expón `:8004` y `:8003` con ngrok y registra las URLs en Meta y en la pasarela.
