# 01 — Descubrimiento operativo y alcance del MVP

**Estado:** Borrador para validación de Dirección · **Fecha:** 2026-11-13

Convención: ✅ dato confirmado por Dirección · 🔶 hipótesis o supuesto por validar.

---

## 1. Hechos confirmados

| # | Hecho |
|---|---|
| ✅1 | La operación de entrega de software está centralizada en el CEO. |
| ✅2 | Carga principal del CEO: resumir solicitudes de clientes, asignarlas, verificar tiempos, costear funcionalidades y gestionar carga frente a horas disponibles del equipo. |
| ✅3 | El CEO revisa diariamente correo y reuniones para mantenerse al tanto. Necesita proteger tiempo para pensar en producto. |
| ✅4 | Clientes se comunican por **WhatsApp y correo**. Equipo interno por **Slack** (principal) y **Jira**. |
| ✅5 | No se miden horas reales (ni en Jira ni en otro sistema). |
| ✅6 | El **CTO estima tiempos**; el **CEO define costos y precios**. |
| ✅7 | Seguimiento reactivo: se interviene cuando aparecen bloqueos. |
| ✅8 | Modelo comercial: **precio cerrado por funcionalidad** en desarrollo; **por horas** en algunos casos de consultoría. |
| ✅9 | 4 proyectos de desarrollo activos; se abren proyectos nuevos periódicamente. |
| ✅10 | Roles de equipo: **diseño, frontend, backend, QA**. Se suman desarrolladores según demanda. |
| ✅11 | Se requiere registrar el **tiempo no disponible** de los desarrolladores (ausencias, horario, razones). |
| ✅12 | El equipo está vinculado como **contratistas extranjeros** en distintos países (zonas horarias y festivos diferentes). |
| ✅13 | El CTO **no necesita** ver costos ni márgenes. 🔶 Excepción pedida el 2026-11-13: CTO y CEO validan el monto de las cuentas de cobro (honorarios) de cada contratista; **confirmar con Dirección** (el CTO verá lo que cobra cada persona, no tarifas ni márgenes de proyectos). |
| ✅14 | Tarifas, margen y umbral de aprobación deben ser **configurables desde administración**. |
| ✅15 | Las ausencias las aprueba el **líder del proyecto**. |
| ✅16 | Dirección prefiere **no depender de Google Cloud para la base de datos**; propone centralizarla en **AWS con Docker** → **decidido: plataforma en AWS, PostgreSQL autogestionado en Docker sobre EC2** (ADR-012). |
| ✅17 | Roles de usuario definidos por Dirección: **CEO, CTO, Project, Desarrollador, QA, Diseño, DevOps**. |

## 2. Proceso AS-IS: solicitud de cliente → entrega

| # | Paso | Responsable | Herramienta | Problema |
|---|---|---|---|---|
| 1 | Cliente solicita | Cliente | WhatsApp / correo | Entrada dispersa e informal |
| 2 | Interpretar y resumir | **CEO** | Manual | Dependencia total del CEO |
| 3 | Estimar tiempo | CTO + CEO | Conversación | Sin formato ni registro estándar |
| 4 | Costear / precio | **CEO** | 🔶 Desconocido | Dependencia total del CEO; sin regla documentada |
| 5 | Cotizar y aprobación del cliente | 🔶 **CEO** | 🔶 Correo / WhatsApp | 🔶 Aceptación informal: no queda registro único de qué se aceptó, a qué precio ni cuándo |
| 6 | Asignar | CEO / CTO | Slack / Jira | Sin visibilidad de capacidad real |
| 7 | Implementar | Equipo | Jira / Slack | Sin registro de horas reales |
| 8 | Seguimiento y bloqueos | **CEO** + CTO | Slack | Reactivo; detección tardía |
| 9 | Entrega y facturación | 🔶 CTO entrega · **CEO** factura | 🔶 Por confirmar | 🔶 Sin criterio formal de "entregado"; la facturación no se cruza con lo entregado ni con las horas reales |
| 10 | Revisión diaria de correo y reuniones | **CEO** | Gmail / Calendar | Consumo diario fijo |

**Riesgo de negocio principal:** con precio cerrado y sin horas reales, los sobrecostos no son visibles y el margen se pierde sin detectarse.

## 3. Matriz de priorización

Escala 1–5. En *Riesgo* y *Esfuerzo*, mayor es peor.

| # | Automatización | Libera CEO | Valor | Riesgo | Esfuerzo | Decisión |
|---|---|---|---|---|---|---|
| D | Registro centralizado de solicitudes (cliente → proyecto → funcionalidad) | 4 | 4 | 1 | 2 | **MVP** |
| A | Estimación por rol + costeo con regla estándar | 5 | 5 | 1 | 2 | **MVP** |
| B | Capacidad del equipo por rol y persona | 4 | 4 | 1 | 2 | **MVP** |
| B2 | Registro de tiempo no disponible (ausencias, horario, motivo) | 3 | 4 | 2 (datos personales) | 2 | **MVP** |
| C | Horas reales vs estimadas + alertas | 5 | 5 | 2 | 3 | **MVP** |
| E | Resumen ejecutivo diario/semanal | 4 | 4 | 2 | 2 | **MVP (cierre)** |
| F | Integración Slack (notificaciones) y Jira (sincronización) | 3 | 3 | 2 | 3 | Fase 2 |
| G | Lectura y resumen automático de correo | 4 | 3 | 4 | 3 | Fase 3, previa evaluación de amenazas |
| H | Entrada por WhatsApp | 3 | 3 | 4 | 4 | Por decidir (requiere API oficial de Meta) |
| I1 | Registro de aceptación del cliente y cierre de entrega (con evidencia) | 3 | 4 | 1 | 1 | **MVP** (ya soportado por los estados de la funcionalidad) |
| I2 | Cotización formal (documento al cliente) y facturación | 🔶 3 | 🔶 4 | 🔶 3 (datos fiscales) | 🔶 3 | Fase 2, tras responder Q3, Q4 y Q7 |

## 4. MVP — "De la solicitud a la entrega, con margen protegido"

**Objetivo empresarial:** el CEO deja de ser paso obligatorio en estimación, asignación y seguimiento; interviene solo por excepción.

### Proceso TO-BE

1. **Registro:** la solicitud se registra como *funcionalidad* dentro de un proyecto (carga manual por CEO, CTO o líder de proyecto).
2. **Estimación:** el CTO estima horas por disciplina (diseño, frontend, backend, QA).
3. **Costeo automático:** el sistema calcula costo interno y precio sugerido con la política de precios de la sociedad.
4. **Aprobación por excepción:** el precio se aprueba automáticamente si cumple la política; si la incumple o supera el umbral, requiere aprobación de Dirección. *(Control humano.)*
5. **Aceptación del cliente:** con el precio aprobado, el CEO envía la cotización por su canal habitual (fuera de la plataforma en el MVP) y registra la respuesta del cliente: *aceptada* o *rechazada*, siempre con nota de evidencia (p. ej. enlace o asunto del correo, fecha, quién aceptó). Ninguna funcionalidad pasa a desarrollo sin aceptación registrada. Un rechazo es definitivo; si el cliente pide cambios, se registra una funcionalidad nueva o una nueva revisión de la estimación. *(Control humano; solo el CEO.)*
6. **Asignación:** el CTO o líder de proyecto asigna viendo capacidad disponible.
7. **Registro de horas:** el equipo registra horas reales por funcionalidad, o en categorías no productivas (reuniones internas, soporte, capacitación).
8. **Tiempo no disponible:** cada persona registra ausencias con categoría, horario y motivo; el líder aprueba; la capacidad se recalcula.
9. **Alertas:** 80 % y 100 % de horas consumidas, fecha vencida, horas sin registrar, ausencias en conflicto con asignaciones. Primero al CTO / líder; escalan a Dirección solo si no se resuelven a tiempo.
10. **Entrega y cierre:**
    - *Entregada:* QA aprueba la funcionalidad (QA, líder del proyecto, CTO o CEO). Si encuentra defectos, la devuelve a desarrollo con nota.
    - *Cerrada:* el líder del proyecto, el CTO o el CEO la cierran cuando el cliente confirma la recepción 🔶. Al cerrar se congela la comparación horas reales vs. estimadas, que alimenta el resumen ejecutivo y futuras estimaciones.
    - *Facturación:* en el MVP la hace el CEO fuera de la plataforma. Las funcionalidades **entregadas o cerradas aún no facturadas** aparecen en el resumen ejecutivo como lista de pendientes por facturar 🔶.
11. **Resumen ejecutivo:** qué va bien, qué está en riesgo, qué decisiones requieren a Dirección y qué está pendiente por facturar.

### Fórmulas propuestas 🔶 (parametrizables por sociedad)

```
costo_interno     = Σ (horas_estimadas_disciplina × costo_hora_disciplina)
costo_ajustado    = costo_interno × (1 + contingencia%)
precio_sugerido   = costo_ajustado / (1 − margen_objetivo%)

capacidad_semana(persona) = horas_horario − ausencias_aprobadas − festivos
disponible_semana(persona) = capacidad_semana − horas_asignadas_planificadas
```

Aprobación automática 🔶 si `precio_final ≥ precio_sugerido` **y** `precio_final ≤ umbral_aprobacion`. En cualquier otro caso → aprobación de Dirección.

### Fuera del MVP (deliberadamente)

Lectura de correo, WhatsApp, sincronización con Jira, Slack, cotización formal al cliente, facturación, conversión de monedas, sincronización con Directory API y Calendar.

## 5. Preguntas abiertas

| # | Pregunta | Impacto |
|---|---|---|
| ~~Q1~~ | ✅ Configurable en administración (tarifas por disciplina y margen) | — |
| ~~Q2~~ | ✅ Umbral configurable en administración | — |
| Q3 | ¿Cómo se envía la cotización y cómo la aprueba el cliente? 🔶 Supuesto aplicado: el CEO la envía por correo o WhatsApp y registra la aceptación con nota de evidencia | Paso 5 TO-BE / I2 fase 2 |
| Q4 | ¿Quién factura, cuándo (por hito, por entrega, anticipo + saldo) y con qué herramienta? 🔶 Supuesto aplicado: el CEO factura fuera de la plataforma tras la entrega | Paso 10 TO-BE / I2 fase 2 |
| Q15 | ¿Qué cuenta como "entregado" para el cliente: aprobación de QA, paso a producción o aceptación explícita del cliente? 🔶 Supuesto aplicado: QA aprueba → *entregada*; confirmación del cliente → *cerrada* | Paso 10 TO-BE |
| ~~Q5~~ | ✅ El CTO no ve costos ni márgenes por defecto | — |
| ~~Q6~~ | ✅ Aprueba el líder del proyecto. 🔶 Si la persona está en varios proyectos: aprueba cualquiera de los líderes afectados y los demás reciben notificación | Flujo de tiempo no disponible |
| Q7 | ¿Los proyectos se facturan desde AUXO LLC (USD), AUXO SAS (COP) o ambas? | Moneda por proyecto |
| Q8 | ¿Cuántas personas tiene el equipo, cuántas horas/semana y en qué zona horaria? | Capacidad, dimensionamiento |
| Q9 | ¿Interpretación correcta de "tiempo fuera"? (ausencias + tiempo no productivo) | Alcance B2 |
| Q10 | ¿Existe ya una cuenta u organización de AWS? | Configuración inicial de cuentas |
| Q12 | 🔶 Supuesto aplicado: CTO y Project **no** ven el precio al cliente (se puede abrir después) | Permiso `pricing.client_price.view` |
| Q13 | 🔶 Supuesto aplicado: Project solo crea **borradores** de estimación; el CTO o el CEO la envían | Permisos de estimación |
| Q14 | 🔶 Supuesto aplicado: DevOps es responsable de operar la base de datos (respaldos, parches, alertas) | Runbooks y alertas |
| Q11 | ⚖️ Contratistas extranjeros: validar con asesoría legal que registrar horario y "aprobar" ausencias no genere riesgo de reclasificación laboral en sus países | Redacción del flujo (aprobación vs. aviso de no disponibilidad) |
