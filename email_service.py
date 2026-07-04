"""
PermisosRH — Servicio de correo electronico
Configura tus datos en config_correo.py antes de usar
"""
import smtplib, os
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders

try:
    from config_correo import SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SMTP_FROM, SMTP_TLS
    email_configured = True
except ImportError:
    email_configured = False
    SMTP_HOST = SMTP_PORT = SMTP_USER = SMTP_PASS = SMTP_FROM = SMTP_TLS = None


def _send(to, subject, html, attachment_path=None):
    if not email_configured:
        print(f"[EMAIL] No configurado - se omite envio a {to}")
        return False
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"]    = SMTP_FROM or SMTP_USER
    msg["To"]      = to
    msg.attach(MIMEText(html, "html", "utf-8"))
    if attachment_path and os.path.isfile(attachment_path):
        fname = os.path.basename(attachment_path)
        with open(attachment_path, "rb") as f:
            part = MIMEBase("application", "octet-stream")
            part.set_payload(f.read())
        encoders.encode_base64(part)
        part.add_header("Content-Disposition", f'attachment; filename="{fname}"')
        msg.attach(part)
    try:
        if SMTP_TLS:
            server = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10)
            server.ehlo()
            server.starttls()
            server.ehlo()
        else:
            server = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=10)
        server.login(SMTP_USER, SMTP_PASS)
        server.sendmail(SMTP_USER, to, msg.as_string())
        server.quit()
        print(f"[EMAIL] OK - Enviado a {to}")
        return True
    except Exception as e:
        print(f"[EMAIL] ERROR enviando a {to}: {e}")
        raise


def _base_template(color, icono, titulo, cuerpo):
    return f"""<!DOCTYPE html><html lang="es"><head><meta charset="UTF-8">
<style>
body{{font-family:Arial,sans-serif;background:#f4f6f9;margin:0;padding:20px}}
.c{{max-width:560px;margin:0 auto;background:#fff;border-radius:12px;overflow:hidden;box-shadow:0 2px 12px rgba(0,0,0,.08)}}
.h{{background:{color};padding:26px 30px;text-align:center}}
.h .ico{{font-size:38px;margin-bottom:6px}}
.h h1{{color:#fff;margin:0;font-size:21px;font-weight:700}}
.b{{padding:26px 30px}}
.b p{{color:#444;font-size:15px;line-height:1.6;margin:0 0 12px}}
.box{{background:#f8f9fb;border-radius:8px;padding:14px 18px;margin:14px 0;border-left:4px solid {color}}}
.row{{display:flex;justify-content:space-between;padding:5px 0;border-bottom:1px solid #eee;font-size:14px}}
.row:last-child{{border-bottom:none}}
.key{{color:#777;font-weight:500}}
.val{{color:#222;font-weight:600;text-align:right;max-width:300px}}
.badge{{display:inline-block;padding:4px 14px;border-radius:20px;font-size:13px;font-weight:700;background:{color};color:#fff;margin:6px 0}}
.ft{{background:#f8f9fb;padding:14px 30px;text-align:center;color:#999;font-size:12px;border-top:1px solid #eee}}
</style></head><body>
<div class="c">
  <div class="h"><div class="ico">{icono}</div><h1>{titulo}</h1></div>
  <div class="b">{cuerpo}</div>
  <div class="ft">PermisosRH - Sistema de Gestion de Permisos y Licencias<br>Este correo es generado automaticamente, no responder.</div>
</div></body></html>"""


def _box(rows):
    items = "".join(
        f'<div class="row"><span class="key">{k}</span><span class="val">{v}</span></div>'
        for k, v in rows
    )
    return f'<div class="box">{items}</div>'


def email_solicitud_recibida(empleado, solicitud, jefe_email):
    detalles = _box([
        ("Empleado",     f"{empleado['nombre']} {empleado['apellido']}"),
        ("Tipo",         solicitud["tipo"]),
        ("Fecha inicio", solicitud["fecha_inicio"]),
        ("Fecha fin",    solicitud["fecha_fin"]),
        ("Dias",         str(solicitud["dias"])),
        ("Motivo",       solicitud.get("motivo") or "-"),
        ("Codigo",       solicitud["codigo"]),
    ])
    cuerpo = f"""<p>Hola,</p>
    <p>Tienes una nueva solicitud de permiso pendiente de revision:</p>
    {detalles}
    <p>Ingresa al sistema para aprobar o rechazar esta solicitud.</p>
    <p style="color:#888;font-size:13px">Accede en: <strong>http://localhost:5000</strong></p>"""
    html = _base_template("#1A5FA8", "📋", "Nueva solicitud pendiente", cuerpo)
    _send(jefe_email, f"[PermisosRH] Nueva solicitud - {solicitud['tipo']} de {empleado['nombre']}", html)


def email_aprobado(empleado, solicitud, observaciones="", archivo_path=None):
    obs = f'<p><strong>Observaciones:</strong> {observaciones}</p>' if observaciones else ""
    detalles = _box([
        ("Codigo",       solicitud["codigo"]),
        ("Tipo",         solicitud["tipo"]),
        ("Fecha inicio", solicitud["fecha_inicio"]),
        ("Fecha fin",    solicitud["fecha_fin"]),
        ("Dias",         str(solicitud["dias"])),
    ])
    cuerpo = f"""<p>Hola <strong>{empleado['nombre']}</strong>,</p>
    <p>Tu solicitud de permiso ha sido <span class="badge">Aprobada</span></p>
    {detalles}{obs}
    <p style="color:#555;font-size:13px">Puedes ver el detalle en el sistema.</p>"""
    html = _base_template("#1A7A42", "✅", "Solicitud aprobada", cuerpo)
    _send(empleado["email"],
          f"[PermisosRH] Solicitud aprobada - {solicitud['tipo']}",
          html, attachment_path=archivo_path)


def email_rechazado(empleado, solicitud, observaciones=""):
    if observaciones:
        obs = f'<div style="background:#fff3f3;border-left:4px solid #B03030;padding:12px 16px;border-radius:6px;margin:12px 0"><strong>Motivo del rechazo:</strong><br>{observaciones}</div>'
    else:
        obs = "<p>No se indico un motivo especifico. Consulta con tu jefe directo.</p>"
    detalles = _box([
        ("Codigo",       solicitud["codigo"]),
        ("Tipo",         solicitud["tipo"]),
        ("Fecha inicio", solicitud["fecha_inicio"]),
        ("Fecha fin",    solicitud["fecha_fin"]),
        ("Dias",         str(solicitud["dias"])),
    ])
    cuerpo = f"""<p>Hola <strong>{empleado['nombre']}</strong>,</p>
    <p>Tu solicitud de permiso ha sido <span class="badge" style="background:#B03030">Rechazada</span></p>
    {detalles}{obs}
    <p style="color:#555;font-size:13px">Si tienes dudas, comunicate con RRHH.</p>"""
    html = _base_template("#B03030", "❌", "Solicitud rechazada", cuerpo)
    _send(empleado["email"],
          f"[PermisosRH] Solicitud rechazada - {solicitud['tipo']}",
          html)


def email_nueva_cuenta(empleado, username, password):
    detalles = _box([
        ("Usuario",             username),
        ("Contrasena temporal", password),
        ("Rol",                 empleado.get("rol","empleado").upper()),
    ])
    cuerpo = f"""<p>Hola <strong>{empleado['nombre']} {empleado['apellido']}</strong>,</p>
    <p>Tu cuenta en <strong>PermisosRH</strong> ha sido creada. Tus credenciales:</p>
    {detalles}
    <p style="color:#c00;font-weight:bold">Cambia tu contrasena al ingresar por primera vez.</p>
    <p>Accede en: <strong>http://localhost:5000</strong></p>"""
    html = _base_template("#1A5FA8", "👤", "Bienvenido a PermisosRH", cuerpo)
    _send(empleado["email"], "[PermisosRH] Tus credenciales de acceso", html)


def test_connection():
    if not email_configured:
        return False, "config_correo.py no encontrado"
    try:
        if SMTP_TLS:
            s = smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=8)
            s.ehlo(); s.starttls(); s.ehlo()
        else:
            s = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=8)
        s.login(SMTP_USER, SMTP_PASS)
        s.quit()
        return True, f"Conexion exitosa con {SMTP_HOST}:{SMTP_PORT}"
    except Exception as e:
        return False, str(e)
