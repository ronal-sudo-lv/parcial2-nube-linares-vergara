# ADR-005: Idempotencia con `Idempotency-Key` y resiliencia con timeouts, reintentos y Circuit Breaker

* **Estado:** Aceptado
* **Contexto:** Reintentos de red del cliente o fallos/lentitud de dependencias externas pueden provocar cobros duplicados o agotamiento de recursos por esperas infinitas.
* **Decisión:** Exigir `Idempotency-Key` en operaciones de cobro/reembolso (verificada en Redis + restricción única en PostgreSQL) y configurar *timeouts* explícitos con `httpx.AsyncClient`, reintentos con `tenacity` y *Circuit Breaker* con `pybreaker` en las llamadas externas.
* **Consecuencias:**
  * **Positivas:** Previene dobles cobros ante reintentos y evita fallos en cascada cuando una dependencia externa se degrada.
  * **Negativas / Trade-offs:** Requiere gestionar TTL de llaves en Redis y definir respuestas de contingencia cuando el circuito está abierto.