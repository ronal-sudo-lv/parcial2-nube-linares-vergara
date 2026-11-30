# ADR-004: Anti-Corruption Layer (ACL) para Pasarela de Pagos, Trello y WhatsApp

* **Estado:** Aceptado
* **Contexto:** Los sistemas externos (pasarela de pagos simulada, API REST de Trello y canal/enlaces de WhatsApp) tienen esquemas, códigos de respuesta y limitaciones propias que no deben contaminar el modelo de dominio de **TechCore Cloud**.
* **Decisión:** Implementar adaptadores bajo un **Anti-Corruption Layer (ACL)** en `pagos-service` (para la pasarela y sus modos `NORMAL`, `LENTO`, `FALLO_TRANSITORIO`, `RECHAZO`) y en `notificaciones-ops-service` (para crear/leer tarjetas en Trello y generar/enviar avisos por WhatsApp).
* **Consecuencias:**
  * **Positivas:** Aislamiento del dominio interno frente a cambios en APIs externas y facilidad para cambiar o simular proveedores sin tocar la lógica de negocio.
  * **Negativas / Trade-offs:** Requiere escribir capas de traducción de modelos y pruebas específicas para cada adaptador.