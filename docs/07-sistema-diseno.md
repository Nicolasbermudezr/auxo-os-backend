# 07 — Sistema de diseño AUXO

**Estado:** Borrador (2026-11-13). Construido **solo desde la descripción escrita de la marca**: no había captura, logotipo vectorial, archivos tipográficos ni manual oficial. Por eso **ningún valor es OBSERVADO**. Cada decisión lleva su proveniencia:

| Etiqueta | Significado |
|---|---|
| **DESCRITO** | Tomado del texto del prompt de marca (p. ej. la paleta aproximada). |
| **INFERIDO** | Deducido razonablemente de esa descripción. |
| **PROPUESTO** | Decisión nueva para poder implementar; no es marca aprobada. |

Si aparecen recursos oficiales (logotipo, fuentes, manual), **prevalecen** sobre todo lo de este documento.

## Dónde vive

| Entregable | Archivo |
|---|---|
| Referencia navegable (tokens, componentes con vista previa, guías) | Artefacto «AUXO» de tipo Design System (privado; compártelo desde su menú) |
| **E.** Especificación legible por máquinas | `design/auxo/auxo-brand-spec.json` (repo auxo-os-frontend) |
| **F.** Tokens de implementación (CSS + Tailwind v4) | `src/styles/auxo.css` (repo auxo-os-frontend), importado en `globals.css` |
| Fuente única de todo lo anterior | `design/auxo/generate.py` (repo auxo-os-frontend) — `python3 design/auxo/generate.py` desde la raíz del frontend |

Los valores se cambian **solo en `generate.py`** y se regenera; el generador falla si algún par de texto/fondo baja de 4,5:1 (o 3:1 en bordes y foco) en cualquiera de los dos temas.

## A. ADN de marca

AUXO (tecnología, consultoría, ingeniería de software) se presenta **premium, contemporánea, tecnológica, minimalista, editorial** y con expresividad controlada [DESCRITO]. Sus señales de reconocimiento:

1. **Violeta casi negro** como superficie (`violet-950` #1D142A) [DESCRITO].
2. **Tipografía blanca grande y ligera** como elemento compositivo [DESCRITO].
3. **Luz puntual**: cian, azul eléctrico, violeta y magenta concentrados en focos, con forma orgánica [DESCRITO].
4. **Composición editorial asimétrica** con mucho espacio negativo y **trazos finos** que conectan contenido [DESCRITO].
5. Alternancia **oscuro inmersivo / claro editorial** [DESCRITO].

No es estética de software empresarial convencional: nada de "todo en tarjetas", sombras genéricas ni gradientes en controles.

## B. Fundamentos

### Color

Primitivos (no se usan directamente en componentes):

| Token | Valor | Proveniencia | Uso |
|---|---|---|---|
| `violet-950` | #1D142A | DESCRITO | Fondo oscuro principal |
| `violet-800` | #422B78 | DESCRITO | Acentos y superficies secundarias |
| `electric-600` | #4A2FE8 | DESCRITO | Rellenos luminosos y brillos |
| `cyan-400` | #59B9EF | DESCRITO | Luces, trazos, acento de texto en oscuro |
| `magenta-500` | #FE437B | DESCRITO | Acento orgánico puntual |
| `white` | #FFFFFF | DESCRITO | Texto en oscuro, fondo editorial claro |
| `violet-900`, `violet-850`, `violet-600`, `mist-*` | ver JSON | PROPUESTO | Elevaciones, bordes y textos secundarios con sesgo violeta |

Semánticos por tema (oscuro = identidad; claro = editorial y Product por defecto): `bg`, `surface-1`, `surface-2`, `surface-accent`, `ink`, `ink-muted`, `ink-subtle`, `accent`, `accent-fill`, `on-accent`, `highlight`, `ambient-cyan`, `line`, `line-strong`, `focus-ring`, `status-{success,warning,danger,info}` y sus `-soft`.

Decisiones derivadas del contraste (calculado, no estimado):

- **El azul eléctrico no es texto sobre oscuro** (2,4:1) → en oscuro es relleno (`accent-fill`, texto blanco 7,3:1) y brillo.
- **El cian no es texto sobre claro** (2,2:1) → por eso `accent` vale cian en oscuro y azul eléctrico en claro.
- **El magenta** es texto válido solo sobre `bg`/`surface-1` oscuros (≥ 4,9:1); en claro, solo marcas grandes. Nunca significa error.
- Estados **[PROPUESTO]** con su propio verde, ámbar, rojo y azul, distintos de los acentos de marca, siempre con texto o icono.

### Tipografía [PROPUESTO]

No hay fuente oficial identificada. Sustitutas elegidas por rasgos: **Sora** (display geométrica, pesos 200–300), **Manrope** (texto/UI), **JetBrains Mono** (datos). Escala: `display` 96 · `heading-xl` 64 · `heading-l` 44 · `heading-m` 30 · `heading-s` 20 · `body-lg` 18 · `body` 15 · `caption` 13 · `nav` 12 (MAYÚSCULAS, tracking 0,14em) · `button` 14 · `data-label` 11 · `data-value` 14. En código todos son fluidos con `clamp()` (`--auxo-text-*`). Titulares nunca por encima de 300.

### Espacio, radios, bordes, sombras [PROPUESTO salvo indicación]

- Escala 4px: `space-1` 4 → `space-10` 160. Gutter 16 / 32 / 48.
- Radios: `radius-pill` (acciones; la píldora es DESCRITA), `radius-lg` 24 (imágenes de proyecto), `radius-md` 14 (paneles Product), `radius-sm` 8 (inputs), `radius-xs` 4.
- Bordes: `border-hairline` 1px (DESCRITO: trazos delicados), `border-control` 1,5px.
- `glow-electric`, `glow-cyan` solo en Expressive; `elevation-1` solo en capas flotantes.

### Layout y breakpoints [PROPUESTO]

`bp-sm` 640 (1→2 columnas) · `bp-md` 900 (aparece la navegación horizontal) · `bp-lg` 1200 (grilla asimétrica completa) · `bp-xl` 1536 (crece el margen, no el texto). Contenedores: `container-max` 1280 (Product), `container-wide` 1440 (Expressive), `measure` 65ch.

### Movimiento [PROPUESTO — la referencia es estática]

Duraciones `instant` 90 · `fast` 160 · `base` 240 · `slow` 420 · `ambient` 12s. Curvas `standard`, `enter`, `exit`. Con `prefers-reduced-motion: reduce` no hay desplazamientos ni brillos animados.

## C. Componentes

Cada uno tiene guía y vista previa en el artefacto. Resumen:

| Componente | Proveniencia | Esencia |
|---|---|---|
| Button | DESCRITO (outline píldora) + PROPUESTO (primary, ghost, tamaños) | 44px, `radius-pill`, borde 1,5px; hover invierte; un primary por vista |
| TextLink | INFERIDO | `accent` subrayado; variante `nav` en MAYÚSCULAS espaciadas |
| Header | DESCRITO + PROPUESTO | Marcador de logotipo, navegación pequeña, acción píldora, trazo inferior |
| Hero | DESCRITO + PROPUESTO | Titular `display` ligero, grilla 7/5, un brillo fuera del texto |
| ServiceList | DESCRITO + PROPUESTO | Lista editorial con trazos finos, no tarjetas |
| ProjectCard | DESCRITO + PROPUESTO | Imagen 4:3 `radius-lg`, metadatos bajo un trazo, grilla asimétrica |
| CallToAction | DESCRITO + PROPUESTO | Bloque `surface-accent`, titular ligero, botón invertido |
| Footer | DESCRITO + PROPUESTO | Columnas de enlaces y franja legal con trazos finos |
| TextField | PROPUESTO | Etiqueta visible, `surface-2`, borde `line-strong`, error con `aria-invalid` |
| StatusBadge | PROPUESTO | Píldora `status-*-soft` + icono + texto |
| DataTable | PROPUESTO | `data-label` mono, cifras tabulares, filas con trazo, sin cebra |

**Logotipo:** no hay vectorial. Se usa un **marcador tipográfico** («AUXO» en la familia display, tracking amplio) en tamaño y posición; no debe publicarse como logotipo ni reconstruirse.

## D. Patrones

- **Expressive:** oscuro inmersivo → sección clara de portafolio → oscuro; un hero por página; servicios como lista; proyectos en grilla asimétrica con desfases; un CTA de cierre.
- **Product (AUXO OS):** tema claro por defecto (oscuro disponible); navegación superior o lateral; resumen arriba (cifras clave), detalle debajo; acciones a la derecha del título; tablas dentro de su propio contenedor con desplazamiento horizontal; estados con `StatusBadge`; confirmaciones en la propia página.
- **Responsive:** 1 columna por debajo de `bp-sm`; nada provoca desplazamiento horizontal de la página; objetivos táctiles ≥ 44px.
- **Accesibilidad:** foco visible `focus-ring` 2px; navegación completa por teclado; texto ≥ 4,5:1 en ambos temas; contenido largo envuelve; `lang="es"`.

## G. Gobernanza

- Cambios de tokens: solo en `generate.py`, con revisión; el generador valida contraste.
- Un componente nuevo se documenta con su proveniencia y se añade al artefacto.
- **Debes:** fondo violeta como reconocimiento; titulares ligeros; luz solo en focos; tokens semánticos; trazos finos y aire antes que cajas.
- **No debes:** negro puro como fondo de marca; azul eléctrico como texto en oscuro; cian como texto en claro; magenta para errores; gradientes en controles; más de un brillo o un magenta por vista; alterar el logotipo; colores ajenos a la paleta.

## H. Checklist de validación de una pantalla

1. ¿Se reconoce como AUXO (violeta profundo, tipografía ligera grande, luz puntual)?
2. ¿Todos los colores salen de tokens semánticos (`--auxo-*` / utilidades `auxo-*`), sin hex sueltos?
3. ¿Texto ≥ 4,5:1 y foco visible en ambos temas?
4. ¿Un solo brillo y como mucho un magenta?
5. ¿Titulares en 200–300, navegación en estilo `nav`, cifras tabulares?
6. ¿Se separa con espacio y trazos finos antes que con tarjetas y sombras?
7. ¿Funciona a 400px sin desplazamiento horizontal?
8. ¿Respeta `prefers-reduced-motion`?
9. ¿Lo nuevo está marcado PROPUESTO frente a lo DESCRITO?

## Uso en AUXO OS (Tailwind v4)

Los tokens ya están cargados en `globals.css` sin cambiar la apariencia actual. Para adoptarlos en una vista:

```tsx
<section className="auxo-dark bg-auxo-bg text-auxo-ink">            {/* tema oscuro de identidad */}
  <h1 className="auxo-heading-l">Honorarios</h1>
  <p className="auxo-body text-auxo-ink-muted">…</p>
  <button className="rounded-auxo-pill bg-auxo-accent-fill text-auxo-on-accent">Enviar</button>
</section>
```

**Estado (2026-12-04):** la app ya usa la identidad AUXO en todas las pantallas.

- **Puente de paletas** (`frontend/src/app/globals.css`): las escalas `brand-*` y `slate-*` de Tailwind se redefinen con la paleta AUXO (violeta eléctrico y grises «mist»). `slate-500` se oscureció a `#6f6585` para cumplir 4,5:1 como texto secundario. Los tonos intermedios derivados están marcados [PROPUESTO].
- **Componentes** (`frontend/src/components/ui/`): `Button` (píldora), `Input` / `Textarea` / `NativeSelect` + `Field` (etiqueta visible, ayuda, error con `aria-invalid`), `Badge` (StatusBadge con icono + texto), `Table` (DataTable), `Panel` / `PageHeader` / `Stat`, `ConfirmButton` (confirmación en diálogo para acciones delicadas), `SubmitButton` (estado de envío). Los tonos de cada estado viven en `src/lib/tones.ts`.
- **Foco visible** global de 2px con `--auxo-focus-ring`, y `prefers-reduced-motion` respetado.

Pendiente: cargar Sora, Manrope y JetBrains Mono con `next/font` (hoy rige la pila de respaldo del sistema).
