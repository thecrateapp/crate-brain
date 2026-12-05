# Facetas de artista, álbum y track: sellos, escenas, versiones y aplicación en Crate

Estado: **aprobado el 2026-12-05**; los 77 sellos del borrador, validados ese día como
muestra inicial. La entrega 1 está implementada según su
[plan](../plans/2026-12-05-featured-labels-and-facets.md), sin reconstruir el catálogo
servido y con la exactitud sin medir. La parte de Crate no está hecha. Amplía el
[diseño del catálogo](2026-12-03-music-catalog-service-design.md) y sustituye «Sellos en la normalización de tags» (sección 6) y las secciones 15.5 a 15.7.

## 1. Para qué

Usar sellos y escenas para crear listas, radios y recorridos: una radio solo de Relapse,
una lista de N temas de Warp o de Fat Wreck. Para eso hace falta saber qué discos
pertenecen a cada sello, con facetas en artistas, álbumes y tracks, y controlar qué se
aplica solo y qué se revisa.

| Criterio de éxito (propuesto) | Objetivo |
|---|---|
| Radio de un sello destacado | solo suenan tracks de discos con ese sello y el rol pedido; la excepción son los artistas cuyo sello solo consta en el artista (sección 5) |
| Pertenencia disco–sello, muestra de 200 verificada por ti | 95 % correcta o más |
| Valores manuales o aprobados sobrescritos, o rechazados que reaparecen | ninguno |
| Llamadas al LLM desde un barrido o el enriquecimiento | ninguna |
| Catálogo apagado o sin configurar | Crate funciona como hoy |

## 2. Punto de partida (medido el 2026-12-05)

**Crate 3.8.0** tiene facetas de artista `scene`, `era`, `origin` y `label` con confianza
(alta, media, baja) y procedencia (`legacy`, `manual`, `ai_inference`), máximo 12 por
artista, identificadas por un slug del nombre. Las usan la radio, los *paths*, las listas
inteligentes y las mezclas de inicio. Todos resuelven faceta → artistas → todos sus
tracks. «Infer facets» consulta solo un LLM, solo para artistas, y nada se guarda sin
aprobación. No hay cliente del catálogo.

Leyendo las migraciones, la tabla de valores canónicos (`genre_taxonomy_facet_values`) no
admite la dimensión `label`; si es así, no se podrían fusionar grafías de un sello. **No
se ha probado.**

**crate-brain** publica en el artista hasta 5 sellos cualesquiera y en el álbum hasta 20
ediciones oficiales con nombres de sello, sin identificadores. Los discos de
`Various Artists` no dan álbum.

Discos de la biblioteca por sello, sobre el snapshot `auto/2026-12-04` (solo MusicBrainz,
uniendo por nombre exacto del sello):

| Sello | Edición original: álbumes / tracks | Con reediciones del sello | Todo lo de sus artistas |
|---|---:|---:|---:|
| Relapse | 149 / 1.864 | 196 / 2.523 | 495 / 5.664 |
| Warp | 77 / 964 | 81 / 998 | 101 / 1.243 |
| Sub Pop | 24 / 211 | 31 / 282 | 118 / 1.013 |
| Dischord | 29 / 422 | 29 / 422 | 41 / 681 |
| Oihuka | 24 / 321 | 34 / 440 | 126 / 1.974 |
| Fat Wreck | 5 / 77 | 5 / 77 | 25 / 402 |

- La faceta de 5 sellos solo contiene 39 de los 44 artistas de Relapse y 7 de los 9 de
  Oihuka.
- 35 identificadores de MusicBrainz empiezan por «Warp»: el nombre no identifica un sello.
- De 11.505 álbumes de la biblioteca (agrupados por artista y título), 10.049 tienen
  release MBID, 10.030 están en el volcado y en 9.007 esa edición nombra un sello. De las
  copias del volcado, 9.683 aparecen en las ediciones que guarda el catálogo.
- De 8.666 grupos de lanzamiento de la biblioteca con sello en el primer año, 2.715 tienen
  dos o más sellos ese año; los ejemplos revisados son licencias y coediciones.

## 3. Registro de sellos destacados

Un fichero `src/merge/featured_labels.toml`, con el mismo régimen que `scenes.toml`: **solo
lo marcado `reviewed = true` tiene efecto, y solo lo marcas tú.**

```toml
[[label]]
facet = "relapse"                 # nombre de la faceta; el slug sale de él como en Crate
mbids = ["4189cc4f-fb38-4d62-8271-dbd247585117"]
discogs_ids = []                  # además de los enlazados desde MusicBrainz
aliases = ["relapse records"]
tag_match = "anywhere"            # o "marked": con records o como tag entero
takes_genre = false               # true: sub pop no da además "pop"
reviewed = false
```

- La identidad son los identificadores, fijados a mano. Dos sellos homónimos nunca se unen
  por nombre.
- Un sello hijo o una división solo cuenta si se añade su identificador.
- Es una lista editorial: ni el tamaño ni la concentración de género miden la influencia
  de un sello. El catálogo aporta datos para revisarla.
- Los 77 candidatos del [borrador](2026-12-05-featured-labels-draft.md) están en el
  registro con `reviewed = true`: validados el 2026-12-05 como muestra inicial. Se
  añadirán más (ver 9.5).
- **Consecuencia:** el registro tiene efecto desde la siguiente fusión y construcción del
  catálogo; el actualizador no detecta un cambio del registro (decisión P2). Con el
  temporizador activo, la primera ejecución que reconstruya publica los sellos sin otro
  permiso, esté o no medida la exactitud (sección 10). Hoy no hay temporizador instalado.

## 4. Pertenencia de un disco a un sello

Se calcula en la fusión para cada grupo de lanzamiento y sello del registro, mirando
**todas** sus ediciones, no solo las 20 publicadas:

- ediciones oficiales de MusicBrainz con un `label_mbid` de la entrada;
- releases de Discogs no marcados `Unofficial Release` del master enlazado al grupo (solo
  si enlaza exactamente uno), con un identificador de Discogs de la entrada.

| Rol | Condición |
|---|---|
| `original` | el sello está en alguna edición oficial del primer año |
| `reissue` | solo en ediciones posteriores |
| `undated` | no hay fechas suficientes para saberlo; no cuenta como original |

Cada relación guarda las ediciones del primer año con el sello sobre el total, los países,
las fuentes y la confianza: alta si el sello está en la mayoría de las ediciones del
primer año, media si en minoría o si el rol es `reissue`, baja si solo lo dice Discogs.
Las licencias del primer año cuentan como originales; los recuentos permiten endurecer la
regla sin cambiar los datos. `[no label]` y `Not On Label` no cuentan.

Un artista pertenece a un sello si tiene al menos un disco `original`. Sin límite de 5.

**Limitación de esta entrega:** los recopilatorios de `Various Artists`, importantes en
algunos sellos, quedan fuera porque el catálogo no los tiene como álbum.

## 5. Facetas por nivel

Cada valor tiene la forma que Crate necesita: `dimension`, `slug`, `name`, `confidence`,
`sources` y, cuando aplica, `role` y `label_mbid`. Dimensiones: `origin`, `era`, `scene`,
`label` y `version`.

| Faceta | Artista | Álbum | Track |
|---|---|---|---|
| `origin` | ciudad y país, como dos valores | la del artista | la del artista |
| `era` | hasta 4 décadas principales | década de su primera publicación | la de su álbum |
| `label` | sellos destacados donde tiene un disco original | los suyos, con rol; nunca los del artista | los de su álbum |
| `scene` | las que publica hoy el catálogo | las del artista cuyos años incluyan el primer año del disco | las de su álbum |
| `version` | no tiene | tipo de disco y edición de tu copia | tipo de su álbum y marca del título |

- Lo heredado se calcula al consultar; no se guarda copiado.
- Una escena solo baja a álbumes si su definición está revisada y tiene años. Las que
  llegan por tag o P135 sin definición revisada se quedan en el artista.
- **Valores que solo constan en el artista** (puestos a mano, aprobados desde la IA,
  antiguos, o escenas sin definición revisada): radios, listas y recorridos los siguen
  resolviendo como hoy, artista → todos sus tracks. La resolución disco a disco se usa
  solo cuando el catálogo tiene una relación disco–sello para ese artista y sello, o la
  escena tiene definición revisada con años. Sin esta regla, un sello que añadas a mano a
  un artista o una escena como `madchester` se quedarían sin música. A cambio, la radio de
  un sello puede incluir toda la obra de un artista cuyo sello solo consta en el artista.
- **Década principal** de un artista: la que reúne al menos el 15 % de sus álbumes y EP de
  estudio, hasta cuatro. El umbral está sin calibrar.
- Con los valores actuales, 35 artistas de la biblioteca superan el máximo de 12 de Crate
  (30 de ellos con seis décadas o más). Si aun así se supera, el orden de preferencia es
  manual, `origin`, `scene`, `label`, `era`.

## 6. Versiones

| Valores | Se aplica a | Fuente | Confianza |
|---|---|---|---|
| `live`, `compilation`, `remix`, `demo`, `soundtrack`, `ep`, `single` | álbum y sus tracks | tipos del grupo de lanzamiento | alta |
| `studio` (álbum sin tipo secundario) | álbum y sus tracks | ausencia de otro tipo | media |
| `original edition`, `later edition` | tu copia del álbum | año del release de tu copia frente al primero del grupo | media: un año posterior no prueba que sea reedición |
| `live`, `remix`, `demo`, `acoustic` | track | marca entre paréntesis o corchetes en el título | baja hasta medir una muestra |

«Reedición en un sello» no es una versión: es el rol de la relación disco–sello
(*Scream Bloody Gore* de Death es una reedición en Relapse).

En la biblioteca (2026-12-05): de 9.454 grupos de lanzamiento, 1.035 son directos, 928
recopilatorios, 252 de remixes, 119 bandas sonoras y 45 demos. De 9.762 copias con fecha,
1.799 son de un año posterior al primero (1.433, tres años o más). Marcan en el título
«live» 22.397 tracks, «remix» 3.372, «demo» 1.627 y «acoustic» 320.

`remaster` y `deluxe` quedan fuera: necesitan volver a extraer Discogs y enlazar cada
release de MusicBrainz con el suyo. En la biblioteca los mencionan 390 y 521 títulos de
álbum (`deluxe`, `expanded` o `anniversary` en el segundo caso).

## 7. Normalización de tags

`GET /v1/tags/normalize` pasa a reconocer **solo los sellos del registro**. Sustituye la
regla D, sus listas (`BARE`, `ORDINARY`, `EXCLUDED`, `CLAIMING`) y la tabla `labels` de
23.848 nombres.

- `tag_match = "anywhere"`: en cualquier parte (`punk oihuka` → `punk` y Oihuka).
- `tag_match = "marked"`: seguido de `records`, `recordings`, `discos` o `label`, o el tag
  entero si es el nombre completo.
- `takes_genre` conserva el caso de `sub pop`. `motown` sigue dando escena y sello.
- Se devuelve el nombre de la faceta y las grafías del registro.
- **Consecuencia:** un sello que no esté en la lista (`bad boy records`) no se detecta
  hasta añadirlo, y desaparecen falsos positivos como `black label society` o
  `field recordings`.

Estimación simulada con 77 candidatos: 50 tags de artista de MusicBrainz (328 parejas
artista–tag) darían sello, frente a 503 (1.024) con las reglas de la rama
`fix/tag-label-rules`; en los tags de Last.fm de la biblioteca, 44 (89) frente a 188
(374). La lista de nombres corrientes de la simulación era más corta que la del borrador.
Esa rama no se fusiona: este cambio la deja sin objeto.

## 8. Catálogo y API

- La fusión calcula la pertenencia y las facetas por valor; el catálogo gana tablas para el
  registro y las relaciones disco–sello, y pierde `labels`.
- Requiere reconstruir canónico y catálogo desde el snapshot actual, sin descargas, con tu
  permiso. Referencia medida: 962 s la fusión y 502 s el catálogo; se espera algo más
  (estimación).
- Los perfiles `ArtistProfile`, `AlbumProfile` y `TrackProfile` **no cambian**. Las
  respuestas ganan `meta.facet_values`. No confundir con `meta.facets`, que sigue siendo la
  procedencia por campo. Añadirlo requiere tu aprobación.
- Los sellos que ya publican los perfiles (hasta 5 en el artista, ediciones en el álbum)
  siguen igual. La faceta `label` de `meta.facet_values` solo contiene sellos destacados, y
  es la que usa Crate.
- El lote de álbumes acepta `release_mbid` opcional (tu copia) para la edición.
- Rutas nuevas: `GET /v1/labels?q=`, `GET /v1/labels/{slug}`,
  `GET /v1/labels/{slug}/albums?role=&limit=&offset=`, `GET /v1/labels/{slug}/artists` y las
  equivalentes de `/v1/scenes`. Sirven para explorar fuera de la biblioteca; las radios
  sobre tu colección usan lo guardado en Crate. Las dos de discos y artistas de un sello
  admiten `min_confidence` (por defecto, todo), y cada artista lleva la mejor confianza de
  sus discos originales.

## 9. Crate

Plan propio en su repositorio. Todas las llamadas al catálogo salen de tareas en segundo
plano, idempotentes y cancelables.

### 9.1 Almacenamiento y precedencia

- Facetas del catálogo en tabla propia: entidad (artista, álbum o, para las marcas de
  versión del título, track; por `entity_uid`), dimensión, slug, nombre, rol, confianza, fuentes, versión de catálogo y lote. Nunca con
  `replace_artist_facets`, que borra la curación.
- Las facetas aprobadas o manuales de álbum necesitan sitio: hoy solo hay tabla de artista.
- **Rechazos:** al quitar en revisión un valor del catálogo se guarda (entidad, dimensión,
  slug) y ningún barrido lo repone hasta que lo deshagas.
- Una vista de facetas efectivas por track aplica la herencia de la sección 5, incluida la
  regla de los valores que solo constan en el artista, y la precedencia: manual, IA
  aprobada, catálogo al nivel configurado, datos antiguos; menos los rechazos.
- La radio, los dos conjuntos de consultas de *paths*, las listas inteligentes, las mezclas
  de inicio y las consultas de facetas pasan a usar esa vista.
- Migraciones: procedencia `catalog`, dimensión `version`, tablas nuevas y, si se confirma,
  `label` en los valores canónicos.

### 9.2 Qué se aplica solo

| Momento | Por defecto | Configurable |
|---|---|---|
| Barrido inicial en lote | se aplica solo | sí: automático o revisión, y nivel mínimo por dimensión |
| Catálogo nuevo (refresco) | se aplica solo, solo sobre valores del catálogo | sí |
| Enriquecimiento de contenido nuevo | se aplica solo | sí |
| «Infer facets» de uno en uno | revisión; se puede modificar | no |
| LLM | revisión; se puede modificar | no; nunca en lotes ni enriquecimiento |

- Nivel mínimo por defecto: `medium` (alta o media). Lo de menos nivel se guarda, pero no
  se muestra fuera de la revisión ni alimenta radios.
- Cada barrido tiene **vista previa** (cuántos valores por dimensión añade, cambia y quita)
  y se puede **deshacer** entero.
- Si el nombre o el título no coincide con el identificador, no se aplica nada y la entidad
  queda listada para revisión.

### 9.3 «Infer facets» con catálogo y LLM

1. Se consulta el catálogo. La revisión muestra cada valor con confianza y fuentes.
2. Si `origin`, `era`, `scene` o `label` están vacías o por debajo del nivel y la acción de
   IA está disponible, se **ofrece** «Refinar con IA» para esas dimensiones. No se llama
   sin pedirlo. `version` no se refina con el LLM.
3. El LLM recibe los valores del catálogo como datos y propone solo lo que falta.
4. La misma revisión marca el origen de cada valor. Nada se guarda sin aprobación.

- Sin modelo no hay botón. Sin catálogo, «Infer facets» funciona como hoy.
- Un `label` vacío no cuenta como hueco: no estar en un sello destacado es lo normal. Se
  puede pedir el refinamiento igualmente.
- Un sello que proponga el LLM sin ningún disco que lo respalde en el catálogo se marca
  «sin respaldo».
- Álbumes: necesita una acción de IA nueva; `artists.facets.infer` es solo de artista.

En la biblioteca, 1.073 de 1.140 artistas tienen origen y época en el catálogo con
confianza alta o media, y solo 23 tienen escena: el refinamiento se ofrecerá casi siempre,
por la escena. La confianza la asignan reglas y **su acierto no está medido**.

### 9.4 Radios, listas y recorridos

- Radio, lista o recorrido de un sello: tracks de discos con rol `original` por defecto; la
  petición puede incluir `reissue`.
- Escena: tracks de discos que la reciben según la sección 5.
- En ambos casos se aplica la regla de los valores que solo constan en el artista.
- Las versiones se pueden excluir o exigir; por defecto no se excluye ninguna. Las marcas
  del título, de confianza baja, no filtran mientras estén por debajo del nivel mínimo.

### 9.5 Gestionar sellos y escenas desde el admin (segunda iteración, sin diseñar)

Pedido el 2026-12-05: poder añadir con facilidad, desde la interfaz de admin de Crate,
sellos y escenas validadas, que siguen el mismo patrón (una entrada de registro
revisada), y que además el LLM pueda sugerirlas. Queda para la segunda iteración. **No
está diseñado, planificado ni hecho; necesita su propio diseño.**

Se mantienen las reglas de esta entrega: una sugerencia del LLM no tiene efecto hasta que
la apruebas, y ningún identificador suyo vale sin comprobarlo contra el catálogo.

Ese diseño tendrá que decidir, al menos:

- dónde vive la lista que manda (el TOML del repositorio, Crate o ambos) y cómo llega a
  `crate-brain`;
- cuándo se aplica. Hoy un sello o una escena nuevos solo tienen efecto al reconstruir a
  mano, o en la siguiente ejecución del actualizador con volcados nuevos, porque este no
  detecta cambios del registro (decisión P2);
- cómo se valida una entrada antes de aceptarla (identificadores de MusicBrainz,
  homónimos, forma de reconocerla en un tag), lo que hoy se mira en el informe de sellos;
- de dónde salen los candidatos y su vista previa en la interfaz: el catálogo solo guarda
  los sellos del registro, así que buscar otro sello, ver sus ediciones y homónimos o
  cuántos discos ganaría una escena exige datos o rutas nuevas en `crate-brain`;
- qué sugiere el LLM (sellos, escenas con lugares, géneros y años, o ambos), con qué datos
  de la biblioteca y cuándo se le pide.

## 10. Exactitud

- La precisión del catálogo nunca se ha medido y el conjunto de referencia sigue sin
  verificar. Antes de dar por buena esta entrega: muestra de 200 relaciones disco–sello y
  200 marcas de versión en títulos, verificadas por ti.
- Cobertura: en la medida del 2026-12-03, 10.294 de 11.806 álbumes tenían `release-group`
  en el volcado. El resto no puede recibir facetas del catálogo sin mejorar su
  identificación en Crate.
- Escenas: 1 definición revisada de 105 (`rock radical vasco`, 1980–1990). Solo esa se
  limitaría hoy a discos de sus años; el resto de escenas publicadas se resuelve por
  artista.

## 11. Entregas

1. `crate-brain`: registro y revisión de la lista, pertenencia, facetas por valor, nueva
   normalización de tags y rutas. Reconstrucción local con permiso.
2. Crate, artistas: cliente, tabla, rechazos, políticas, barrido con vista previa e
   «Infer facets» con oferta de refinamiento.
3. Crate, álbumes y tracks: almacenamiento, vista efectiva, consumidores, radios por sello y
   escena, e «Infer facets» de álbum.
4. Después: `remaster` y `deluxe`, recopilatorios de `Various Artists` y despliegue.

## 12. Decisiones

| # | Decisión | Estado |
|---|---|---|
| 1 | Los tags reconocen solo los sellos del registro y la rama `fix/tag-label-rules` no se fusiona | aprobada el 2026-12-05 |
| 2 | La radio de un sello usa por defecto ediciones originales | aprobada el 2026-12-05 |
| 3 | Barrido, refresco y enriquecimiento se aplican solos | decidido el 2026-12-05 |
| 4 | Barrido configurable; LLM e «Infer facets» siempre con revisión | pedido el 2026-12-05 |
| 5 | El LLM se ofrece cuando el catálogo no llega; no se llama solo | pedido el 2026-12-05 |
| 6 | Nivel mínimo por defecto `medium` | aprobada el 2026-12-05 |
| 7 | `meta.facet_values` sin cambiar los perfiles | aprobada el 2026-12-05 |
| 8 | Una escena solo baja a discos de sus años | aprobada el 2026-12-05 |
| 9 | Época de artista: hasta 4 décadas con el 15 % o más | aprobada el 2026-12-05 |
| 10 | Valores de `version` y ninguna exclusión por defecto | aprobada el 2026-12-05 |
| 11 | Marcas de versión en títulos con confianza baja hasta medirlas | aprobada el 2026-12-05 |
| 12 | `Various Artists` fuera de la primera entrega | aprobada el 2026-12-05 |
| 13 | La lista de sellos destacados | los 77 candidatos validados el 2026-12-05 como muestra inicial |
| 14 | Los valores que solo constan en el artista siguen arrastrando todos sus tracks | aceptada expresamente el 2026-12-05 |

Decisiones de la entrega 1, aprobadas con su plan el 2026-12-05:

| # | Decisión | Motivo | Alternativa descartada |
|---|---|---|---|
| P1 | El registro solo afecta a `/v1/tags/normalize`. La fusión sigue leyendo géneros sin sellos | así marcar `sub pop` no quita el género `pop` a ningún artista ni mueve la cobertura | pasarlo también a la fusión |
| P2 | El actualizador **no** detecta cambios del registro ni del código de fusión: aplicarlos exige reconstruir a mano, con permiso, o esperar a la siguiente ejecución con volcados nuevos | hoy pasa igual con `scenes.toml` | ampliar la huella: marcar una entrada bastaría para que la siguiente ejecución reconstruya y publique |
| P3 | El «primer año» de un disco es el de la edición oficial fechada más antigua de MusicBrainz **o** Discogs | si MusicBrainz solo conoce la reedición, Discogs evita contarla como original. A cambio, un año erróneo y temprano convierte originales en reedición | solo MusicBrainz |
| P4 | La mayoría para confianza alta se cuenta sobre las ediciones de MusicBrainz del primer año. Si solo Discogs sostiene el original, baja | sumar las dos fuentes cuenta dos veces la misma edición física | sumar ambas |
| P5 | En un sello `marked`, una marca tras un nombre de una palabra solo vale al principio del tag (`sun records` sí, `blue sun records` no). El tag entero (`sun`, `factory`) lo sigue nombrando | es el arreglo de falsos positivos aprobado en la rama anterior | marca en cualquier posición |
| P6 | El catálogo gana `release_years` con todas las ediciones oficiales fechadas, para saber si una copia es posterior | el catálogo solo guarda 20 ediciones por álbum. Coste estimado, sin medir: unos 450 MB | usar solo esas 20: 320 copias de la biblioteca presentes en el volcado no salen en ellas (no medido cuántas son oficiales con fecha) |
| P7 | `GET /v1/labels/{slug}/albums` devuelve por defecto `role=original` | coincide con la radio | todos los roles |
| P8 | La edición de una copia solo se pide por el lote de álbumes (`release_mbid`) | es la vía que usará Crate | parámetro también en `GET` |
| P9 | En un disco compartido, el sello cuenta para el artista del álbum (el primero acreditado) | es el artista que ya tiene el catálogo | todos los acreditados |
