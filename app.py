from flask import Flask, jsonify, render_template, request
import hmac
import json
import math
import os
import requests
from datetime import datetime, timedelta, timezone
from time import monotonic
from zoneinfo import ZoneInfo

app = Flask(__name__)

ARCHIVO_EVENTOS = "eventos_detectados.json"

LAT_BOGOTA = 4.7110
LON_BOGOTA = -74.0721

MAGNITUD_CANDIDATO_ACELEROGRAFICO = 4.0


# ============================================================
# CONSULTA API OFICIAL SGC
# Proxy integrado en el servicio principal
# ============================================================

URL_SGC = "https://api.sgc.gov.co/biweekly/biweekly_earthquakes"


def consultar_sgc(dias):
    ahora = datetime.now(timezone.utc)
    inicio = ahora - timedelta(days=dias)

    parametros = {
        "startdate": inicio.strftime("%Y-%m-%dT%H:%M:%S"),
        "enddate": ahora.strftime("%Y-%m-%dT%H:%M:%S")
    }

    encabezados = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/153.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Origin": "https://www.sgc.gov.co",
        "Referer": "https://www.sgc.gov.co/"
    }

    comienzo = monotonic()

    respuesta = requests.get(
        URL_SGC,
        params=parametros,
        headers=encabezados,
        timeout=45
    )

    duracion = round(monotonic() - comienzo, 2)

    respuesta.raise_for_status()
    datos = respuesta.json()

    if not isinstance(datos, dict):
        raise ValueError("La respuesta no es un objeto JSON")

    if datos.get("type") != "FeatureCollection":
        raise ValueError("La respuesta no es FeatureCollection")

    features = datos.get("features")

    if not isinstance(features, list) or not features:
        raise ValueError("El SGC no devolvio eventos validos")

    metadata = datos.get("metadata")

    if not isinstance(metadata, dict):
        raise ValueError("La respuesta no contiene metadata valida")

    total = metadata.get("count")

    if total is not None and total != len(features):
        raise ValueError(
            "El total de metadata no coincide con los eventos recibidos"
        )

    total_original = len(features)

    features_sgc = [
        feature
        for feature in features
        if (
            isinstance(feature, dict)
            and isinstance(feature.get("properties"), dict)
            and str(
                feature["properties"].get("agency", "")
            ).strip().upper() == "SGC"
        )
    ]

    if not features_sgc:
        raise ValueError(
            "La consulta no contiene eventos de agencia SGC"
        )

    datos["features"] = features_sgc
    datos["metadata"]["count"] = len(features_sgc)

    print(
        "FILTRO DE AGENCIAS:",
        f"Originales={total_original},",
        f"SGC={len(features_sgc)},",
        f"Excluidos={total_original - len(features_sgc)}"
    )

    return datos, parametros, duracion



# ============================================================
# DISTANCIA ENTRE DOS PUNTOS
# ============================================================

def distancia_km(lat1, lon1, lat2, lon2):

    radio_tierra = 6371.0

    lat1_rad = math.radians(lat1)
    lat2_rad = math.radians(lat2)

    diferencia_lat = math.radians(lat2 - lat1)
    diferencia_lon = math.radians(lon2 - lon1)

    a = (
        math.sin(diferencia_lat / 2) ** 2
        + math.cos(lat1_rad)
        * math.cos(lat2_rad)
        * math.sin(diferencia_lon / 2) ** 2
    )

    c = 2 * math.atan2(
        math.sqrt(a),
        math.sqrt(1 - a)
    )

    return radio_tierra * c


# ============================================================
# LEER FUENTE CANÃ“NICA
# ============================================================

def obtener_eventos_almacenados():

    url_remota = (
        "https://raw.githubusercontent.com/"
        "monitoreozjqyML1/Monitor_Sismico_SGC/"
        "main/eventos_detectados.json"
    )

    antiguedad_maxima_minutos = 30

    def extraer_eventos(datos, exigir_catalogo_canonico=False):
        if isinstance(datos, dict):
            eventos = datos.get("eventos")

            if exigir_catalogo_canonico:
                resumen = datos.get("resumen")
                actualizado = datos.get("actualizado")

                if not isinstance(resumen, dict):
                    raise ValueError("Falta el resumen del catálogo.")

                total_declarado = resumen.get("total_eventos")
                if not isinstance(total_declarado, int) or isinstance(total_declarado, bool):
                    raise ValueError("El total declarado de eventos no es válido.")

                if not isinstance(actualizado, str) or not actualizado.strip():
                    raise ValueError("Falta la fecha de actualización del catálogo.")

                try:
                    fecha_actualizacion = datetime.fromisoformat(
                        actualizado.replace("Z", "+00:00")
                    )
                    if fecha_actualizacion.tzinfo is None:
                        raise ValueError("La fecha no contiene zona horaria.")
                except (TypeError, ValueError) as error:
                    raise ValueError(
                        "La fecha de actualización no es válida."
                    ) from error

                ahora = datetime.now(fecha_actualizacion.tzinfo)
                antiguedad = (ahora - fecha_actualizacion).total_seconds()

                if antiguedad < -300:
                    raise ValueError("La fecha del catálogo está demasiado adelantada.")

                if antiguedad > antiguedad_maxima_minutos * 60:
                    raise ValueError(
                        "El catálogo remoto supera los 30 minutos de antigüedad."
                    )

            if isinstance(eventos, dict):
                registros = list(eventos.values())
            elif isinstance(eventos, list):
                registros = eventos
            else:
                raise ValueError("El JSON no contiene un catálogo de eventos válido.")

            if exigir_catalogo_canonico and total_declarado != len(registros):
                raise ValueError(
                    "El total declarado no coincide con el número de eventos."
                )

        elif isinstance(datos, list) and not exigir_catalogo_canonico:
            registros = datos
        else:
            raise ValueError("La raíz del JSON tiene un formato inválido.")

        if not registros or not all(isinstance(e, dict) for e in registros):
            raise ValueError("El catálogo está vacío o contiene registros inválidos.")

        return registros

    try:
        respuesta = requests.get(
            url_remota,
            timeout=15,
            headers={"Cache-Control": "no-cache"}
        )
        respuesta.raise_for_status()

        eventos_remotos = extraer_eventos(
            respuesta.json(),
            exigir_catalogo_canonico=True
        )

        print("EVENTOS CARGADOS DESDE GITHUB:", len(eventos_remotos))
        return eventos_remotos

    except Exception as error:
        print(
            "ERROR LEYENDO EVENTOS REMOTOS; "
            "SE USARÁ EL RESPALDO LOCAL:",
            error
        )

    try:
        with open(ARCHIVO_EVENTOS, "r", encoding="utf-8") as archivo:
            datos_locales = json.load(archivo)

        eventos_locales = extraer_eventos(datos_locales)
        print("EVENTOS CARGADOS DESDE ARCHIVO LOCAL:", len(eventos_locales))
        return eventos_locales

    except Exception as error:
        print("ERROR LEYENDO EVENTOS LOCALES:", error)
        return []


def preparar_evento_web(evento):

    resultado = dict(evento)

    # --------------------------------------------------------
    # Coordenadas: conservar ambos nombres si existen.
    # No recalcular si ya vienen del monitor.
    # --------------------------------------------------------

    if resultado.get("latitud") is None and resultado.get("lat") is not None:
        resultado["latitud"] = resultado.get("lat")

    if resultado.get("longitud") is None and resultado.get("lon") is not None:
        resultado["longitud"] = resultado.get("lon")

    if resultado.get("lat") is None and resultado.get("latitud") is not None:
        resultado["lat"] = resultado.get("latitud")

    if resultado.get("lon") is None and resultado.get("longitud") is not None:
        resultado["lon"] = resultado.get("longitud")

    # --------------------------------------------------------
    # Distancia: usar siempre la calculada y almacenada
    # por el monitor.
    # --------------------------------------------------------

    if resultado.get("distancia_bogota") is None:

        if resultado.get("distancia_km") is not None:
            resultado["distancia_bogota"] = resultado.get(
                "distancia_km"
            )

        elif resultado.get("distancia") is not None:
            resultado["distancia_bogota"] = resultado.get(
                "distancia"
            )

    if resultado.get("distancia") is None:
        resultado["distancia"] = resultado.get(
            "distancia_bogota"
        )

    # --------------------------------------------------------
    # Hora: hora_local es la representación prioritaria.
    # fecha_local se mantiene como respaldo histórico.

        resultado["hora_local"] = resultado.get("fecha_local")


    # --------------------------------------------------------
    # Magnitud / tipo
    # --------------------------------------------------------

    if resultado.get("magnitud") is None and resultado.get("mag") is not None:
        resultado["magnitud"] = resultado.get("mag")

    if not resultado.get("tipo_magnitud") and resultado.get("magType"):
        resultado["tipo_magnitud"] = resultado.get("magType")

    # --------------------------------------------------------
    # Lugar / agencia
    # --------------------------------------------------------

    if not resultado.get("lugar") and resultado.get("place"):
        resultado["lugar"] = resultado.get("place")

    if not resultado.get("agencia"):
        resultado["agencia"] = "SGC"

    # --------------------------------------------------------
    # Estructuras que la interfaz espera.
    # No se generan datos PGA nuevos.
    # --------------------------------------------------------

    if "alertas" not in resultado:
        resultado["alertas"] = []

    if "acelerografia_bogota" not in resultado:
        resultado["acelerografia_bogota"] = None

    if "alerta_pga" not in resultado:
        resultado["alerta_pga"] = None

    # --------------------------------------------------------
    # Candidato visual para la interfaz.
    # Esto NO modifica la lÃ³gica del monitor.
    # --------------------------------------------------------

    magnitud = resultado.get("magnitud")

    try:
        es_candidato = (
            magnitud is not None
            and float(magnitud)
            >= MAGNITUD_CANDIDATO_ACELEROGRAFICO
        )
    except (TypeError, ValueError):
        es_candidato = False

    if "candidato_acelerografico" not in resultado:
        resultado["candidato_acelerografico"] = es_candidato

    return resultado


# ============================================================
# PÃGINA PRINCIPAL
# ============================================================

@app.route("/")
def monitor():

    return render_template(
        "monitor.html"
    )


# ============================================================
# API DE EVENTOS
#
# FUENTE ÃšNICA:
# eventos_detectados.json
#
# No consulta directamente al SGC.
# El monitor_sgc_cloud.py es quien consulta SGC,
# normaliza los eventos y actualiza este archivo.
# ============================================================

@app.route("/api/eventos")
def api_eventos():

    try:

        eventos = [
            preparar_evento_web(evento)
            for evento in obtener_eventos_almacenados()
            if isinstance(evento, dict)
        ]

        eventos_colombia = sum(
            1
            for evento in eventos
            if "colombia"
            in str(evento.get("lugar", "")).lower()
        )

        candidatos_acelerograficos = sum(1 for evento in eventos if evento.get("candidato_acelerografico") is True)

        fecha_consulta = datetime.now(
            ZoneInfo("America/Bogota")
        ).strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        return jsonify({

            "ok": True,

            "fecha_consulta": fecha_consulta,

            "eventos_recibidos": len(eventos),

            "eventos_validos": len(eventos),

            "eventos_invalidos": 0,

            "eventos_colombia": eventos_colombia,

            "candidatos_acelerograficos":
                candidatos_acelerograficos,

            "eventos_magnitud_4_o_mas":
                candidatos_acelerograficos,

            "eventos": eventos
        })

    except Exception as error:

        print(
            "ERROR GENERAL API:",
            error
        )

        return jsonify({

            "ok": False,

            "error": str(error),

            "eventos": []

        }), 500



# ============================================================
# ============================================================
# API SGC
# Proxy autenticado para GitHub Actions
# ============================================================

@app.route("/api/sgc/eventos", methods=["GET"])
def api_sgc_eventos():

    clave_configurada = os.environ.get("SGC_PROXY_TOKEN")

    if not clave_configurada:
        return jsonify({
            "estado": "error",
            "error": "Servicio sin clave configurada"
        }), 503

    autorizacion = request.headers.get("Authorization", "")
    esquema, separador, clave_recibida = autorizacion.partition(" ")

    if (
        not separador
        or esquema.lower() != "bearer"
        or not hmac.compare_digest(
            clave_recibida,
            clave_configurada
        )
    ):
        return jsonify({
            "estado": "no_autorizado"
        }), 401

    try:
        datos, parametros, duracion = consultar_sgc(30)

        return jsonify({
            "estado": "exito",
            "periodo_consultado": parametros,
            "tiempo_segundos": duracion,
            "eventos_recibidos": len(datos["features"]),
            "datos": datos
        }), 200

    except Exception as error:
        print("ERROR API SGC:", error)

        return jsonify({
            "estado": "error",
            "error": str(error)
        }), 502


# ============================================================
# DIAGNOSTICO TEMPORAL DE ACCESO AL SGC
# No modifica el monitor ni el catalogo de eventos
# ============================================================

@app.route("/api/sgc/diagnostico", methods=["GET"])
def api_sgc_diagnostico():

    clave_configurada = os.environ.get("SGC_PROXY_TOKEN")

    if not clave_configurada:
        return jsonify({
            "estado": "error",
            "error": "Servicio sin clave configurada"
        }), 503

    autorizacion = request.headers.get("Authorization", "")
    esquema, separador, clave_recibida = autorizacion.partition(" ")

    if (
        not separador
        or esquema.lower() != "bearer"
        or not hmac.compare_digest(
            clave_recibida,
            clave_configurada
        )
    ):
        return jsonify({
            "estado": "no_autorizado"
        }), 401

    ahora = datetime.now(timezone.utc)
    inicio = ahora - timedelta(days=30)

    parametros = {
        "startdate": inicio.strftime("%Y-%m-%dT%H:%M:%S"),
        "enddate": ahora.strftime("%Y-%m-%dT%H:%M:%S")
    }

    perfiles = [
        (
            "monitor_actual",
            {
                "User-Agent": "Monitor-Sismico-SGC/1.0",
                "Accept": "application/json"
            }
        ),
        (
            "navegador",
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/153.0.0.0 Safari/537.36"
                ),
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "es-CO,es;q=0.9,en;q=0.8",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
                "Origin": "https://www.sgc.gov.co",
                "Referer": "https://www.sgc.gov.co/"
            }
        )
    ]

    resultados = []

    for nombre, encabezados in perfiles:
        comienzo = monotonic()

        try:
            respuesta = requests.get(
                URL_SGC,
                params=parametros,
                headers=encabezados,
                timeout=45
            )

            resultado = {
                "perfil": nombre,
                "http_status": respuesta.status_code,
                "duracion_segundos": round(monotonic() - comienzo, 2),
                "content_type": respuesta.headers.get("Content-Type")
            }

            # Inspeccion estructural solamente: nunca devuelve eventos ni
            # el cuerpo de la respuesta del SGC.
            if respuesta.status_code == 200:
                try:
                    datos = respuesta.json()
                    resultado["json_valido"] = True
                    resultado["document_type"] = (
                        datos.get("type") if isinstance(datos, dict) else None
                    )

                    features = (
                        datos.get("features")
                        if isinstance(datos, dict)
                        else None
                    )
                    resultado["features_es_lista"] = isinstance(features, list)
                    resultado["features_count"] = (
                        len(features) if isinstance(features, list) else None
                    )

                    metadata = (
                        datos.get("metadata")
                        if isinstance(datos, dict)
                        else None
                    )
                    resultado["metadata_es_objeto"] = isinstance(metadata, dict)

                    if isinstance(features, list):
                        agencias = {}
                        for feature in features:
                            if not isinstance(feature, dict):
                                continue
                            propiedades = feature.get("properties")
                            if not isinstance(propiedades, dict):
                                continue
                            agencia = str(propiedades.get("agency", "")).strip()
                            if agencia:
                                agencias[agencia] = agencias.get(agencia, 0) + 1
                        resultado["agencias_en_features"] = agencias

                    if isinstance(metadata, dict):
                        resultado["metadata_keys"] = sorted(
                            str(clave) for clave in metadata.keys()
                        )
                        if "agency" in metadata:
                            resultado["metadata_agency"] = metadata.get("agency")
                        if "count" in metadata:
                            resultado["metadata_count"] = metadata.get("count")

                except ValueError:
                    resultado["json_valido"] = False
                    resultado["json_error_tipo"] = "JSONDecodeError"

            resultados.append(resultado)

        except requests.RequestException as error:
            resultados.append({
                "perfil": nombre,
                "http_status": getattr(
                    getattr(error, "response", None),
                    "status_code",
                    None
                ),
                "duracion_segundos": round(monotonic() - comienzo, 2),
                "error_tipo": type(error).__name__
            })

        except Exception as error:
            resultados.append({
                "perfil": nombre,
                "http_status": None,
                "duracion_segundos": round(monotonic() - comienzo, 2),
                "error_tipo": type(error).__name__
            })

    return jsonify({
        "estado": "diagnostico_completado",
        "periodo_consultado": parametros,
        "resultados": resultados
    }), 200

# API PGA BOG.11
# Intermediario Render -> SGC
# ============================================================

@app.route("/api/pga/<event_id>")
def api_pga(event_id):

    url = f"https://archive.sgc.gov.co/events/{event_id}/detail.json"

    headers = {
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.5",
        "Cache-Control": "no-cache",
        "Origin": "https://www.sgc.gov.co",
        "Pragma": "no-cache",
        "Referer": "https://www.sgc.gov.co/",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36"
    }

    try:

        respuesta = requests.get(
            url,
            headers=headers,
            timeout=30
        )

        respuesta.raise_for_status()

        datos = respuesta.json()

        propiedades = datos.get(
            "properties",
            {}
        )

        productos = propiedades.get(
            "products",
            {}
        )

        registros = productos.get(
            "sm",
            []
        )

        if not isinstance(registros, list):
            return jsonify({
                "ok": False,
                "estado": "NO DISPONIBLE",
                "event_id": event_id
            })

        for registro in registros:

            if not isinstance(registro, dict):
                continue

            if registro.get("stationCode") != "BOG":
                continue

            if str(
                registro.get("locationCode")
            ) != "11":
                continue

            return jsonify({
                "ok": True,
                "estado": "OK",
                "event_id": event_id,
                "estacion": {
                    "descripcion": registro.get("description"),
                    "stationCode": registro.get("stationCode"),
                    "locationCode": str(
                        registro.get("locationCode")
                    ),
                    "networkCode": registro.get("networkCode"),
                    "latitude": registro.get("latitude"),
                    "longitude": registro.get("longitude"),
                    "elevation": registro.get("elevation"),
                    "distanceEpicentral": registro.get(
                        "distanceEpicentral"
                    ),
                    "distanceHipocentral": registro.get(
                        "distanceHipocentral"
                    ),
                    "pgaE": registro.get("pgaE"),
                    "pgaN": registro.get("pgaN"),
                    "pgaZ": registro.get("pgaZ")
                }
            })

        return jsonify({
            "ok": False,
            "estado": "NO DISPONIBLE",
            "event_id": event_id
        })

    except Exception as error:

        return jsonify({
            "ok": False,
            "estado": "NO DISPONIBLE",
            "event_id": event_id,
            "error": str(error)
        }), 502


# ============================================================
# INICIAR FLASK
# ============================================================

if __name__ == "__main__":

    puerto = int(
        os.environ.get(
            "PORT",
            5000
        )
    )

    app.run(
        host="0.0.0.0",
        port=puerto,
        debug=False
    )



