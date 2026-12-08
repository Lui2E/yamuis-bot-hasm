import os
import csv
import io
import time
import logging
import requests
from flask import Flask, request, jsonify

app = Flask(__name__)
logging.basicConfig(level=logging.INFO)

# ==========================================
# VARIABLES DE ENTORNO (RENDER)
# ==========================================
WA_TOKEN = os.environ.get("WA_TOKEN")
PHONE_ID = os.environ.get("PHONE_ID")
WEBHOOK_TOKEN = os.environ.get("WEBHOOK_TOKEN")
ADMIN_PHONE = os.environ.get("ADMIN_PHONE", "")
URL_SHEET_SISTEMAS = os.environ.get("URL_SHEET_SISTEMAS")
URL_SHEET_OPCIONES = os.environ.get("URL_SHEET_OPCIONES")

URL_API = f"https://graph.facebook.com/v21.0/{PHONE_ID}/messages" if PHONE_ID else None

# Caché en memoria (5 minutos) para respuestas instantáneas
CACHE = {"sistemas": [], "opciones": [], "last_update": 0}
CACHE_TTL = 300

# Estado simple en memoria para recepción de tickets a OTIS
ESPERANDO_TICKET = set()


# ==========================================
# LECTURA DE GOOGLE SHEETS (CSV PÚBLICO)
# ==========================================
def leer_csv_sheet(url):
    if not url:
        return []
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
        resp.encoding = "utf-8"
        lector = csv.DictReader(io.StringIO(resp.text))
        return [fila for fila in lector if any(fila.values())]
    except Exception as e:
        logging.error(f"Error leyendo Google Sheet: {e}")
        return []


def obtener_datos(forzar=False):
    ahora = time.time()
    if forzar or (ahora - CACHE["last_update"] > CACHE_TTL) or not CACHE["sistemas"]:
        CACHE["sistemas"] = leer_csv_sheet(URL_SHEET_SISTEMAS)
        CACHE["opciones"] = leer_csv_sheet(URL_SHEET_OPCIONES)
        CACHE["last_update"] = ahora
    return CACHE["sistemas"], CACHE["opciones"]


# ==========================================
# FUNCIONES DE ENVÍO WHATSAPP CLOUD API
# ==========================================
def enviar_payload(payload):
    if not URL_API or not WA_TOKEN:
        logging.error("Faltan WA_TOKEN o PHONE_ID.")
        return
    headers = {
        "Authorization": f"Bearer {WA_TOKEN}",
        "Content-Type": "application/json"
    }
    try:
        r = requests.post(URL_API, json=payload, headers=headers, timeout=10)
        if r.status_code >= 400:
            logging.error(f"Error Meta API {r.status_code}: {r.text}")
    except Exception as e:
        logging.error(f"Excepción enviando mensaje: {e}")


def enviar_texto(telefono, texto):
    enviar_payload({
        "messaging_product": "whatsapp",
        "to": telefono,
        "type": "text",
        "text": {"body": texto}
    })


def enviar_menu_principal(telefono):
    enviar_payload({
        "messaging_product": "whatsapp",
        "to": telefono,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "header": {"type": "text", "text": "🏥 Yamuis | Asistente HASM"},
            "body": {
                "text": "¡Hola! Soy *Yamuis*, el asistente virtual del Hospital de Apoyo San Miguel.\n\nSelecciona una opción para ayudarte:"
            },
            "footer": {"text": "OTIS - Hospital de Apoyo San Miguel"},
            "action": {
                "buttons": [
                    {"type": "reply", "reply": {"id": "MENU_SISTEMAS", "title": "💻 Sistemas HASM"}},
                    {"type": "reply", "reply": {"id": "MENU_OPCIONES", "title": "📋 Info y Consultas"}},
                    {"type": "reply", "reply": {"id": "MENU_SOPORTE", "title": "🛠️ Reportar Falla"}}
                ]
            }
        }
    })


def enviar_boton_volver(telefono, texto):
    enviar_payload({
        "messaging_product": "whatsapp",
        "to": telefono,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": texto},
            "action": {
                "buttons": [
                    {"type": "reply", "reply": {"id": "VOLVER_INICIO", "title": "🔙 Menú Principal"}}
                ]
            }
        }
    })


def enviar_lista_sistemas(telefono):
    sistemas, _ = obtener_datos()
    if not sistemas:
        enviar_boton_volver(telefono, "⚠️ Aún no hay sistemas cargados en la hoja de control.")
        return

    filas = []
    for s in sistemas[:10]:  # WhatsApp permite máx. 10 filas por lista
        filas.append({
            "id": f"SYS_{s.get('id', '').strip()}",
            "title": s.get("nombre", "Sistema")[:24],
            "description": s.get("descripcion", "")[:72]
        })

    enviar_payload({
        "messaging_product": "whatsapp",
        "to": telefono,
        "type": "interactive",
        "interactive": {
            "type": "list",
            "header": {"type": "text", "text": "💻 Sistemas Institucionales"},
            "body": {"text": "Elige un sistema del HASM para ver su enlace de acceso y detalles:"},
            "footer": {"text": "Toca el botón inferior para desplegar"},
            "action": {
                "button": "Ver Sistemas",
                "sections": [{"title": "Plataformas Activas", "rows": filas}]
            }
        }
    })


def enviar_lista_opciones(telefono):
    _, opciones = obtener_datos()
    if not opciones:
        enviar_boton_volver(telefono, "⚠️ Aún no hay opciones informativas configuradas.")
        return

    filas = []
    for o in opciones[:10]:
        filas.append({
            "id": f"OPT_{o.get('id', '').strip()}",
            "title": o.get("titulo", "Opción")[:24],
            "description": o.get("descripcion", "")[:72]
        })

    enviar_payload({
        "messaging_product": "whatsapp",
        "to": telefono,
        "type": "interactive",
        "interactive": {
            "type": "list",
            "header": {"type": "text", "text": "📋 Información y Consultas"},
            "body": {"text": "Selecciona el tema que deseas consultar:"},
            "action": {
                "button": "Ver Opciones",
                "sections": [{"title": "Consultas Frecuentes", "rows": filas}]
            }
        }
    })


# ==========================================
# ENDPOINTS HTTP (CRON + META WEBHOOK)
# ==========================================
@app.route("/", methods=["GET", "HEAD"])
def health():
    return "Yamuis HASM Activo ✅", 200


@app.route("/webhook", methods=["GET", "POST"])
def webhook():
    # Verificación de Meta
    if request.method == "GET":
        token = request.args.get("hub.verify_token")
        challenge = request.args.get("hub.challenge")
        if token == WEBHOOK_TOKEN:
            return challenge, 200
        return "Token inválido", 403

    # Mensajes entrantes
    data = request.get_json(silent=True) or {}
    try:
        entry = data["entry"][0]["changes"][0]["value"]
        if "messages" not in entry:
            return jsonify({"status": "ok"}), 200

        msg = entry["messages"][0]
        telefono = msg["from"]
        tipo = msg.get("type")

        # 1. SI EL USUARIO TOCÓ UN BOTÓN O UNA OPCIÓN DE LISTA
        if tipo == "interactive":
            inter = msg["interactive"]
            accion_id = ""
            if inter["type"] == "button_reply":
                accion_id = inter["button_reply"]["id"]
            elif inter["type"] == "list_reply":
                accion_id = inter["list_reply"]["id"]

            ESPERANDO_TICKET.discard(telefono)

            if accion_id == "VOLVER_INICIO":
                enviar_menu_principal(telefono)

            elif accion_id == "MENU_SISTEMAS":
                enviar_lista_sistemas(telefono)

            elif accion_id == "MENU_OPCIONES":
                enviar_lista_opciones(telefono)

            elif accion_id == "MENU_SOPORTE":
                ESPERANDO_TICKET.add(telefono)
                enviar_texto(
                    telefono,
                    "🛠️ *Soporte Técnico OTIS*\n\nEscribe en un solo mensaje tu *nombre, área/consultorio y el problema* que presentas (ej. _Juan Pérez - Triaje - No imprime HOSIX_):"
                )

            elif accion_id.startswith("SYS_"):
                cod = accion_id.replace("SYS_", "", 1)
                sistemas, _ = obtener_datos()
                encontrado = next((s for s in sistemas if s.get("id", "").strip() == cod), None)
                if encontrado:
                    respuesta = (
                        f"💻 *{encontrado.get('nombre')}*\n\n"
                        f"📌 *Función:* {encontrado.get('descripcion')}\n"
                        f"🔗 *Enlace:* {encontrado.get('url')}\n"
                        f"ℹ️ *Nota:* {encontrado.get('guia')}"
                    )
                    enviar_boton_volver(telefono, respuesta)
                else:
                    enviar_menu_principal(telefono)

            elif accion_id.startswith("OPT_"):
                cod = accion_id.replace("OPT_", "", 1)
                _, opciones = obtener_datos()
                encontrado = next((o for o in opciones if o.get("id", "").strip() == cod), None)
                if encontrado:
                    respuesta = f"📋 *{encontrado.get('titulo')}*\n\n{encontrado.get('respuesta')}"
                    enviar_boton_volver(telefono, respuesta)
                else:
                    enviar_menu_principal(telefono)

            return jsonify({"status": "ok"}), 200

        # 2. SI EL USUARIO ESCRIBIÓ TEXTO
        if tipo == "text":
            texto = msg["text"]["body"].strip()

            # Comando exclusivo para ti: recarga Google Sheets al instante
            if telefono == ADMIN_PHONE and texto.lower() == "/actualizar":
                obtener_datos(forzar=True)
                enviar_texto(ADMIN_PHONE, "✅ Yamuis actualizado desde Google Sheets.")
                return jsonify({"status": "ok"}), 200

            # Comando exclusivo para ti: responder a un ticket
            if telefono == ADMIN_PHONE and texto.startswith("/rta "):
                partes = texto.split(" ", 2)
                if len(partes) == 3:
                    enviar_boton_volver(partes[1], f"👨‍💻 *Respuesta de Soporte OTIS:*\n\n{partes[2]}")
                    enviar_texto(ADMIN_PHONE, f"✅ Respuesta enviada a {partes[1]}")
                else:
                    enviar_texto(ADMIN_PHONE, "❌ Formato: `/rta 519XXXXXXXX Mensaje`")
                return jsonify({"status": "ok"}), 200

            # Si el usuario estaba reportando una falla técnica
            if telefono in ESPERANDO_TICKET:
                ESPERANDO_TICKET.discard(telefono)
                if ADMIN_PHONE:
                    enviar_texto(
                        ADMIN_PHONE,
                        f"🚨 *Nuevo Ticket HASM* ({telefono}):\n{texto}\n\n_Responder:_ `/rta {telefono} [mensaje]`"
                    )
                enviar_boton_volver(
                    telefono,
                    "✅ *Reporte enviado a OTIS.*\nUn ingeniero de sistemas revisará tu caso a la brevedad."
                )
                return jsonify({"status": "ok"}), 200

            # Cualquier saludo o mensaje inicial despliega el menú interactivo
            enviar_menu_principal(telefono)

    except Exception as e:
        logging.error(f"Error procesando webhook: {e}")

    return jsonify({"status": "ok"}), 200


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    app.run(host="0.0.0.0", port=port)
