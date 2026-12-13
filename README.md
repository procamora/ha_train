# Train Fares

[![Validate](https://github.com/procamora/ha_train/actions/workflows/validate.yml/badge.svg)](https://github.com/procamora/ha_train/actions/workflows/validate.yml)
[![Tests](https://github.com/procamora/ha_train/actions/workflows/tests.yml/badge.svg)](https://github.com/procamora/ha_train/actions/workflows/tests.yml)

Integración para Home Assistant que vigila los **precios de los trenes de OUIGO y Renfe (AVE,
Avlo)** en los días de la semana que eliges. Cada día ves cuánto cuesta cada tren de las próximas
semanas y te avisa cuando un precio baja, para decidir qué semana y en qué tren viajas.

> **Aviso:** proyecto no oficial, sin relación con OUIGO ni con Renfe. Usa los mismos datos que
> muestran los buscadores de [ouigo.com](https://www.ouigo.com/es) y [renfe.com](https://www.renfe.com). Si la web cambia, puede dejar de
> funcionar hasta que se actualice. Lee [Cómo funciona](#cómo-funciona) antes de instalarla.

## Qué crea

Cada **ruta** (origen → destino) es un dispositivo con estos sensores, en euros:

| Sensor | Estado | Atributos |
| --- | --- | --- |
| **Más barato** | El tren más barato de todos los días vigilados | fecha, compañía, salida, llegada, duración, tren, `journeys` (todos los trenes de todos los días) |
| **Más barato rápido** | Lo mismo, solo trenes de *N* minutos o menos (180 por defecto) | fecha, compañía, salida, llegada, duración, tren |
| **Próximo _domingo_** (uno por día vigilado) | El tren más barato del próximo domingo | fecha, precio del rápido más barato, `trains` (todos los trenes de ese día) |

Además lanza el evento **`train_fares_price_drop`** cada vez que un tren baja de precio
respecto a la consulta anterior (ver [Aviso de bajada](#aviso-de-bajada-de-precio)).

- Consulta **dos veces al día**: los precios no cambian cada minuto.
- Guarda la última consulta: tras reiniciar Home Assistant los sensores tienen valor al
  momento y no se vuelve a consultar hasta que toca.
- Si una consulta falla, los sensores siguen mostrando los últimos precios conocidos
  (`updated_at` dice de cuándo son).
- **Solo trenes directos**: los viajes con transbordo se descartan al consultar.
- Cada tren lleva su compañía en `operator`: `OUIGO`, `AVE`, `AVLO`…
- **Renfe** cambia de sistema de venta el 25-01-2027. Hasta el 24 se ven todos sus trenes
  con precio; a partir del 25 solo el precio mínimo del día (`renfe_from_price` en los
  sensores de día, `renfe_from` en *Más barato*), sin hora ni tren. Ver
  [Cómo funciona](#cómo-funciona).
- Si una compañía falla, se conservan sus últimos precios y la otra se sigue actualizando.
- Un tren lleno aparece con precio `null` y no cuenta para el más barato.

## Instalación

### HACS

1. HACS → menú ⋮ → *Repositorios personalizados*.
2. Añade `https://github.com/procamora/ha_train` con categoría **Integración**.
3. Busca **Train Fares**, descárgala y reinicia.

### Manual

Copia `custom_components/train_fares` en la carpeta `custom_components` de tu
configuración y reinicia.

## Configuración

*Ajustes → Dispositivos y servicios → Añadir integración → Train Fares*. Eliges origen,
destino, los días de la semana y cuántas semanas por delante (de 1 a 26).

Ejemplo: ida a Madrid los domingos y vuelta lunes, martes o miércoles. Son **dos rutas**:

| Ruta | Días | Sensores (instalación en español) |
| --- | --- | --- |
| Murcia → Madrid | Domingo | `sensor.murcia_madrid_mas_barato`, `sensor.murcia_madrid_mas_barato_rapido`, `sensor.murcia_madrid_proximo_domingo` |
| Madrid → Murcia | Lunes, martes, miércoles | `sensor.madrid_murcia_mas_barato`, `…_mas_barato_rapido`, `…_proximo_lunes`, `…_proximo_martes`, `…_proximo_miercoles` |

En *Configurar* puedes cambiar después los días, las semanas y qué cuenta como tren
rápido (duración máxima).

Cada día vigilado es una consulta. Con 8 semanas, la ruta de los domingos hace 8 consultas
y la de lunes a miércoles 24, dos veces al día. No pongas más días ni semanas de los que
necesites.

## Tarjetas de ejemplo

Nativas de Home Assistant: *Editar panel → Añadir tarjeta → Manual* y pega el YAML.
Usan los IDs del ejemplo anterior; cámbialos por los tuyos.

### 1. Todos los trenes, semana a semana

Una tabla por ruta con cada tren de cada día. ⚡ marca los rápidos y en negrita va el más
barato de cada día.

```yaml
type: markdown
title: 🚄 Murcia → Madrid
content: |
  {%- set dias = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom'] %}
  {%- set trenes = state_attr('sensor.murcia_madrid_mas_barato', 'journeys') or [] %}
  | Día | Compañía | Salida | Llegada | Duración | Precio |
  |:--|:--|:-:|:-:|:-:|--:|
  {%- for fecha, del_dia in trenes | groupby('date') %}
  {%- set precios = del_dia | selectattr('price') | map(attribute='price') | list %}
  {%- set minimo = precios | min if precios else none %}
  {%- for t in del_dia %}
  {%- set precio = ('%.0f €' % t.price) if t.price is not none else 'lleno' %}
  | {{ dias[as_datetime(fecha).weekday()] }} {{ fecha[8:10] }}/{{ fecha[5:7] }} | {{ t.operator }} | {{ '⚡ ' if t.fast }}{{ t.departure }} | {{ t.arrival }} | {{ t.duration }} | {{ ('**' ~ precio ~ '**') if t.price == minimo else precio }} |
  {%- endfor %}
  {%- endfor %}
```

Repite la tarjeta con `sensor.madrid_murcia_mas_barato` para la vuelta.

### 2. Próximo viaje: todos los trenes de cada día

Por cada día vigilado, todos sus trenes con salida, llegada, duración y precio (en negrita el
más barato, ⚡ los rápidos). Pon tus sensores `próximo …` en la lista `sensores`.

```yaml
type: markdown
title: 🚄 Próximo viaje
content: |
  {%- set sensores = [
    ('Ida', 'sensor.murcia_madrid_proximo_domingo'),
    ('Vuelta', 'sensor.madrid_murcia_proximo_lunes'),
    ('Vuelta', 'sensor.madrid_murcia_proximo_martes'),
    ('Vuelta', 'sensor.madrid_murcia_proximo_miercoles'),
  ] %}
  {%- set dias = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom'] %}
  {%- for sentido, e in sensores if state_attr(e, 'trains') %}
  {%- set f = state_attr(e, 'date') %}

  **{{ sentido }} · {{ dias[as_datetime(f).weekday()] }} {{ f[8:10] }}/{{ f[5:7] }}**

  {%- if state_attr(e, 'renfe_from_price') %}
  _Renfe desde {{ '%.0f' % state_attr(e, 'renfe_from_price') }} € (sin detalle de trenes)_
  {%- endif %}

  | Compañía | Salida | Llegada | Duración | Precio |
  |:--|:-:|:-:|:-:|--:|
  {%- for t in state_attr(e, 'trains') %}
  {%- set precio = ('%.0f €' % t.price) if t.price is not none else 'lleno' %}
  | {{ t.operator }} | {{ '⚡ ' if t.fast }}{{ t.departure }} | {{ t.arrival }} | {{ t.duration }} | {{ ('**' ~ precio ~ '**') if t.price == states(e) | float(0) else precio }} |
  {%- endfor %}
  {%- endfor %}
```

### 3. Resumen rápido

```yaml
type: entities
title: 🚄 Próximo viaje
entities:
  - entity: sensor.murcia_madrid_proximo_domingo
    name: Ida, domingo (más barato)
  - type: attribute
    entity: sensor.murcia_madrid_proximo_domingo
    attribute: cheapest_fast_price
    name: Ida, domingo (rápido)
    suffix: €
  - entity: sensor.madrid_murcia_proximo_lunes
    name: Vuelta, lunes
  - entity: sensor.madrid_murcia_proximo_martes
    name: Vuelta, martes
  - entity: sensor.madrid_murcia_proximo_miercoles
    name: Vuelta, miércoles
  - entity: sensor.murcia_madrid_mas_barato_rapido
    name: Ida rápida más barata (8 semanas)
  - entity: sensor.madrid_murcia_mas_barato_rapido
    name: Vuelta rápida más barata (8 semanas)
```

## Aviso de bajada de precio

El evento `train_fares_price_drop` trae: `route`, `date`, `operator`, `train`, `departure`, `arrival`,
`minutes`, `fast`, `old_price` y `new_price`. Esta automatización avisa por Telegram (o por
el `notify` que uses) cuando un tren baja **3 € o más**:

```yaml
alias: Bajada de precio del tren
triggers:
  - trigger: event
    event_type: train_fares_price_drop
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.old_price - trigger.event.data.new_price >= 3 }}"
actions:
  - action: notify.notify
    data:
      message: >-
        🚄 {{ trigger.event.data.route }} ({{ trigger.event.data.operator }})
        {{ as_datetime(trigger.event.data.date).strftime('%d/%m') }}
        {{ trigger.event.data.departure }}{{ ' ⚡' if trigger.event.data.fast }}:
        {{ '%.0f' % trigger.event.data.old_price }} € → {{ '%.0f' % trigger.event.data.new_price }} €
```

## Cómo funciona

OUIGO no tiene una API pública. La integración hace las mismas peticiones que su web
cuando buscas un viaje:

- `GET https://mdw01.api-es.ouigo.com/api/Data/GetStations`: lista de estaciones, sin token.
- `POST https://mdw01.api-es.ouigo.com/api/Token/login`: token anónimo. La web se
  identifica con un usuario y una contraseña de cliente que van dentro de su JavaScript
  público (`main.js`). La integración los lee de ahí en cada consulta: no los guarda ni
  los copia en el código, así que si OUIGO los cambia sigue funcionando.
- `POST https://mdw01.api-es.ouigo.com/api/Sale/journeysearch`: los trenes de un día con
  su precio, una petición por día vigilado y con una pausa de 2 s entre ellas.

Renfe (sin token para el sistema actual; con la clave pública de renfe.com para el nuevo):

- `https://venta.renfe.com/vol/...` (hasta el 24-01-2027): la misma búsqueda que su web
  (protocolo DWR, 5 peticiones por día buscado), con todos los trenes, su precio, el
  producto y si son directos. Las cookies de cada búsqueda van solo en esa búsqueda.
- `https://api.rsv.renfe.com/...` (desde el 25-01-2027): el **calendario de precios** de la
  home de renfe.com, con el token público que pide su web (la clave de API va publicada en
  la página, se lee en cada consulta y no se guarda ni se registra). Solo da el precio
  mínimo de cada día. La búsqueda por tren del sistema nuevo exige el token de su web de
  venta, protegida con sala de espera y reCAPTCHA: **no se usa a propósito**.

**Decisiones a tener en cuenta:**

- Usar estas peticiones fuera de la web probablemente no está permitido por las
  condiciones de uso de OUIGO ni de Renfe, y pueden cambiarlas o bloquearlas sin aviso. Úsala solo
  para uso personal y con pocas consultas.
- La integración se presenta con el **User-Agent de Firefox**, no con uno propio. Fue una
  decisión explícita para que no la bloqueen durante las pruebas; el coste es que OUIGO no
  sabe quién consulta. Está en `USER_AGENT` en `api.py`.
- Si OUIGO responde **403** o **429**, la consulta se para al momento y no se reintenta
  hasta la siguiente programada. Nunca se intenta saltar un captcha o un bloqueo.
- El token no se guarda en disco ni sale en los logs ni en el diagnóstico.

## Uso de los datos

- Este repositorio solo contiene código. No incluye ni redistribuye datos de OUIGO: cada
  instalación consulta su web directamente. Los datos de los tests son inventados.
- Los datos y la marca pertenecen a OUIGO España. Uso privado y personal, no comercial.
- Si representas a OUIGO y quieres que se cambie algo en este proyecto, abre una
  incidencia y se atenderá.

## Desarrollo

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
ruff check . && ruff format --check . && pytest
```

`custom_components/train_fares/api.py` no depende de Home Assistant.

---

## English

Home Assistant integration that watches **OUIGO Spain** train fares on the weekdays you
choose, for the next weeks, and fires `train_fares_price_drop` when a fare goes down.
It uses the same endpoints as ouigo.com (there is no public API), twice a day, one search
per watched day. Not affiliated with OUIGO; for private, non-commercial use only.

## Licencia

El código se publica bajo licencia MIT (ver `LICENSE`). La licencia cubre solo el código de
este repositorio: no da ningún derecho sobre los datos, el nombre ni la marca de OUIGO.
