"""
PermisosRH — Servidor principal Flask
Ejecutar: python server.py
"""
import os, datetime, secrets, io
from flask import Flask, request, jsonify, g, send_file, send_from_directory
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from db import get_conn, init_db
from auth import make_token, login_required, require_role
from email_service import (
    email_solicitud_recibida, email_aprobado, email_rechazado, email_configured
)

# ── App setup ──────────────────────────────────────────────
app = Flask(__name__, static_folder=".", static_url_path="")
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 MB
# Usar rutas del módulo db (soporta Railway persistent volume)
from db import _UPLOAD_DIR as UPLOAD_FOLDER, _EXPORT_DIR as EXPORT_FOLDER
MAX_FILE_MB = 20  # Tamaño máximo por archivo en MB

def allowed_file(filename):
    # Acepta cualquier archivo; bloquea solo extensiones ejecutables peligrosas
    blocked = {"exe","bat","sh","cmd","msi","ps1","vbs","jar"}
    if "." in filename:
        ext = filename.rsplit(".",1)[1].lower()
        return ext not in blocked
    return True

def row_to_dict(row):
    return dict(row) if row else None

# ── CORS manual ────────────────────────────────────────────
@app.after_request
def cors(resp):
    resp.headers["Access-Control-Allow-Origin"]  = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, Authorization"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, PATCH, DELETE, OPTIONS"
    return resp

@app.route("/api/<path:p>", methods=["OPTIONS"])
def options(p): return "", 204

# ═══════════════════════════════════════════════════════════
#  AUTH
# ═══════════════════════════════════════════════════════════
@app.route("/api/auth/login", methods=["POST"])
def login():
    data = request.json or {}
    username = (data.get("username") or "").strip().lower()
    password = data.get("password") or ""
    if not username or not password:
        return jsonify(error="Usuario y contraseña requeridos"), 400

    conn = get_conn()
    user = conn.execute(
        """SELECT u.*, d.nombre as depto
           FROM usuarios u
           LEFT JOIN departamentos d ON u.depto_id=d.id
           WHERE (u.username=? OR u.email=?) AND u.activo=1""",
        (username, username)
    ).fetchone()
    conn.close()

    if not user or not check_password_hash(user["password"], password):
        return jsonify(error="Credenciales inválidas"), 401

    token = make_token(user["id"], user["rol"])
    return jsonify(
        token=token,
        user=dict(
            id=user["id"], nombre=user["nombre"], apellido=user["apellido"],
            email=user["email"], username=user["username"],
            rol=user["rol"], cargo=user["cargo"], depto=user["depto"],
            jefe_id=user["jefe_id"]
        )
    )

@app.route("/api/auth/me")
@login_required
def me():
    u = g.user
    conn = get_conn()
    jefe = conn.execute(
        "SELECT nombre||' '||apellido as nombre FROM usuarios WHERE id=?",
        (u.get("jefe_id"),)
    ).fetchone()
    depto = conn.execute(
        "SELECT nombre FROM departamentos WHERE id=?", (u.get("depto_id"),)
    ).fetchone()
    unread = conn.execute(
        "SELECT COUNT(*) as n FROM notificaciones WHERE usuario_id=? AND leida=0", (u["id"],)
    ).fetchone()["n"]
    conn.close()
    return jsonify(
        id=u["id"], nombre=u["nombre"], apellido=u["apellido"],
        email=u["email"], username=u["username"], rol=u["rol"],
        cargo=u["cargo"], telefono=u.get("telefono"),
        jefe=row_to_dict(jefe), depto=row_to_dict(depto),
        dias_vacaciones=u["dias_vacaciones"], unread=unread
    )

@app.route("/api/auth/change-password", methods=["POST"])
@login_required
def change_password():
    data = request.json or {}
    current = data.get("current", "")
    new_pw  = data.get("new_password", "")
    if len(new_pw) < 6:
        return jsonify(error="La contraseña debe tener al menos 6 caracteres"), 400
    conn = get_conn()
    user = conn.execute("SELECT password FROM usuarios WHERE id=?", (g.user["id"],)).fetchone()
    if not check_password_hash(user["password"], current):
        conn.close()
        return jsonify(error="Contraseña actual incorrecta"), 400
    conn.execute("UPDATE usuarios SET password=? WHERE id=?",
                 (generate_password_hash(new_pw, method="pbkdf2:sha256"), g.user["id"]))
    conn.commit()
    
    # Enviar correo al empleado
    emp = conn.execute("SELECT * FROM usuarios WHERE id=?", (s["empleado_id"],)).fetchone()
    sol = conn.execute("SELECT * FROM solicitudes WHERE id=?", (sid,)).fetchone()
    if emp and emp["email"]:
        try:
            obs = data.get("observaciones","")
            if nuevo == "Aprobado":
                email_aprobado(dict(emp), dict(sol), obs)
            elif nuevo == "Rechazado":
                email_rechazado(dict(emp), dict(sol), obs)
        except Exception as ex:
            print(f"[EMAIL] Error al notificar empleado: {ex}")
    conn.close()
    return jsonify(ok=True)

# ═══════════════════════════════════════════════════════════
#  USUARIOS
# ═══════════════════════════════════════════════════════════

@app.route("/api/usuarios")
@require_role("rrhh", "admin", "jefe")
def list_usuarios():
    conn = get_conn()
    rol_filter = request.args.get("rol", "")
    depto_filter = request.args.get("depto_id", "")
    q = """SELECT u.id, u.nombre, u.apellido, u.email, u.username,
                  u.rol, u.cargo, u.activo, u.telefono, u.dias_vacaciones,
                  u.creado_en, u.jefe_id, u.depto_id,
                  d.nombre as depto,
                  j.nombre||' '||j.apellido as jefe_nombre
           FROM usuarios u
           LEFT JOIN departamentos d ON u.depto_id=d.id
           LEFT JOIN usuarios j ON u.jefe_id=j.id
           WHERE 1=1"""
    params = []
    if rol_filter:
        q += " AND u.rol=?"; params.append(rol_filter)
    if depto_filter:
        q += " AND u.depto_id=?"; params.append(depto_filter)
    # Jefes solo ven su equipo
    if g.user["rol"] == "jefe":
        q += " AND (u.jefe_id=? OR u.id=?)"; params += [g.user["id"], g.user["id"]]
    q += " ORDER BY u.nombre, u.apellido"
    users = [dict(r) for r in conn.execute(q, params).fetchall()]
    for u in users:
        u.pop("password", None)
    conn.close()
    return jsonify(users)

@app.route("/api/usuarios/<int:uid>")
@require_role("rrhh", "admin", "jefe")
def get_usuario(uid):
    conn = get_conn()
    user = conn.execute(
        """SELECT u.*, d.nombre as depto, j.nombre||' '||j.apellido as jefe_nombre
           FROM usuarios u
           LEFT JOIN departamentos d ON u.depto_id=d.id
           LEFT JOIN usuarios j ON u.jefe_id=j.id
           WHERE u.id=?""", (uid,)
    ).fetchone()
    conn.close()
    if not user: return jsonify(error="No encontrado"), 404
    u = dict(user); u.pop("password", None)
    return jsonify(u)

@app.route("/api/usuarios", methods=["POST"])
@require_role("rrhh", "admin")
def create_usuario():
    data = request.json or {}
    required = ["nombre","apellido","email","username","password","rol"]
    for f in required:
        if not data.get(f):
            return jsonify(error=f"Campo requerido: {f}"), 400

    conn = get_conn()
    exists = conn.execute(
        "SELECT id FROM usuarios WHERE username=? OR email=?",
        (data["username"], data["email"])
    ).fetchone()
    if exists:
        conn.close()
        return jsonify(error="Ya existe un usuario con ese username o email"), 409

    conn.execute("""INSERT INTO usuarios
        (nombre,apellido,email,username,password,rol,cargo,depto_id,jefe_id,telefono,dias_vacaciones)
        VALUES (?,?,?,?,?,?,?,?,?,?,?)""", (
        data["nombre"], data["apellido"], data["email"].lower(),
        data["username"].lower(), generate_password_hash(data["password"], method="pbkdf2:sha256"),
        data["rol"], data.get("cargo",""), data.get("depto_id"),
        data.get("jefe_id"), data.get("telefono",""),
        data.get("dias_vacaciones", 15)
    ))
    uid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
    conn.commit(); conn.close()
    return jsonify(ok=True, id=uid), 201

@app.route("/api/usuarios/<int:uid>", methods=["PUT"])
@require_role("rrhh", "admin")
def update_usuario(uid):
    data = request.json or {}
    conn = get_conn()
    fields, vals = [], []
    for col in ["nombre","apellido","email","username","rol","cargo","depto_id","jefe_id","telefono","activo","dias_vacaciones"]:
        if col in data:
            fields.append(f"{col}=?"); vals.append(data[col])
    if data.get("password"):
        fields.append("password=?"); vals.append(generate_password_hash(data["password"], method="pbkdf2:sha256"))
    if not fields:
        conn.close(); return jsonify(error="Nada que actualizar"), 400
    vals.append(uid)
    conn.execute(f"UPDATE usuarios SET {','.join(fields)} WHERE id=?", vals)
    conn.commit(); conn.close()
    return jsonify(ok=True)

@app.route("/api/usuarios/<int:uid>", methods=["DELETE"])
@require_role("admin")
def delete_usuario(uid):
    if uid == g.user["id"]:
        return jsonify(error="No puedes eliminar tu propia cuenta"), 400
    conn = get_conn()
    conn.execute("UPDATE usuarios SET activo=0 WHERE id=?", (uid,))
    conn.commit(); conn.close()
    return jsonify(ok=True)

@app.route("/api/usuarios/reset-password/<int:uid>", methods=["POST"])
@require_role("rrhh", "admin")
def reset_password(uid):
    data = request.json or {}
    new_pw = data.get("password") or secrets.token_urlsafe(10)
    conn = get_conn()
    conn.execute("UPDATE usuarios SET password=? WHERE id=?",
                 (generate_password_hash(new_pw, method="pbkdf2:sha256"), uid))
    conn.commit(); conn.close()
    return jsonify(ok=True, temp_password=new_pw)

# ── Importar desde Excel/CSV ───────────────────────────────
@app.route("/api/usuarios/importar", methods=["POST"])
@require_role("rrhh", "admin")
def importar_usuarios():
    if "file" not in request.files:
        return jsonify(error="Archivo requerido"), 400
    file = request.files["file"]
    ext  = file.filename.rsplit(".", 1)[-1].lower()

    rows = []
    if ext in ("xlsx","xls"):
        wb = openpyxl.load_workbook(file, read_only=True)
        ws = wb.active
        headers = [str(c.value).strip().lower() if c.value else "" for c in next(ws.iter_rows())]
        for row in ws.iter_rows(min_row=2, values_only=True):
            rows.append(dict(zip(headers, row)))
    elif ext == "csv":
        import csv, io as _io
        content = file.read().decode("utf-8-sig")
        reader  = csv.DictReader(_io.StringIO(content))
        rows = [{k.strip().lower(): v for k,v in r.items()} for r in reader]
    else:
        return jsonify(error="Solo se aceptan .xlsx o .csv"), 400

    # Mapeo flexible de columnas
    col_map = {
        "nombre":["nombre","first_name","name"],
        "apellido":["apellido","last_name","apellidos"],
        "email":["email","correo","mail"],
        "username":["username","usuario","user"],
        "password":["password","contraseña","clave","pass"],
        "rol":["rol","role","perfil"],
        "cargo":["cargo","puesto","position","title"],
        "telefono":["telefono","teléfono","phone","celular"],
    }
    def get_col(row, options):
        for opt in options:
            if opt in row and row[opt]:
                return str(row[opt]).strip()
        return None

    conn  = get_conn()
    ok, skipped, errors = 0, 0, []
    for i, row in enumerate(rows, 2):
        nombre   = get_col(row, col_map["nombre"])
        apellido = get_col(row, col_map["apellido"]) or ""
        email    = get_col(row, col_map["email"])
        username = get_col(row, col_map["username"])
        password = get_col(row, col_map["password"]) or secrets.token_urlsafe(8)
        rol      = get_col(row, col_map["rol"]) or "empleado"
        cargo    = get_col(row, col_map["cargo"]) or ""
        telefono = get_col(row, col_map["telefono"]) or ""

        if not nombre or not email:
            errors.append(f"Fila {i}: nombre y email son requeridos")
            continue

        if not username:
            username = email.split("@")[0].lower()

        # Garantizar username único
        base_user = username
        for attempt in range(1, 10):
            exists = conn.execute(
                "SELECT id FROM usuarios WHERE username=? OR email=?",
                (username, email)
            ).fetchone()
            if not exists: break
            existing_email = conn.execute(
                "SELECT id FROM usuarios WHERE email=?", (email,)
            ).fetchone()
            if existing_email:
                skipped += 1
                username = None
                break
            username = f"{base_user}{attempt}"

        if username is None: continue

        try:
            conn.execute("""INSERT INTO usuarios
                (nombre,apellido,email,username,password,rol,cargo,telefono)
                VALUES (?,?,?,?,?,?,?,?)""",
                (nombre, apellido, email.lower(), username,
                 generate_password_hash(password, method="pbkdf2:sha256"), rol, cargo, telefono))
            ok += 1
        except Exception as e:
            errors.append(f"Fila {i}: {str(e)}")

    conn.commit(); conn.close()
    return jsonify(ok=True, importados=ok, omitidos=skipped, errores=errors)

# ── Plantilla de importación ───────────────────────────────
@app.route("/api/usuarios/plantilla")
@require_role("rrhh", "admin")
def plantilla():
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Empleados"
    headers = ["nombre","apellido","email","username","password","rol","cargo","telefono"]
    header_fill = PatternFill("solid", fgColor="1A5276")
    thin = Side(style="thin", color="BDC3C7")
    border = Border(left=thin,right=thin,top=thin,bottom=thin)
    for ci, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=ci, value=h)
        c.font = Font(bold=True, color="FFFFFF", name="Arial")
        c.fill = header_fill
        c.alignment = Alignment(horizontal="center")
        c.border = border
        ws.column_dimensions[get_column_letter(ci)].width = 18

    # Filas de ejemplo
    examples = [
        ["María","García","maria.garcia@empresa.com","mgarcia","MiClave123","empleado","Analista","300-555-0001"],
        ["Pedro","López","pedro.lopez@empresa.com","plopez","MiClave123","jefe","Gerente de Área","300-555-0002"],
    ]
    for ri, row in enumerate(examples, 2):
        for ci, val in enumerate(row, 1):
            c = ws.cell(row=ri, column=ci, value=val)
            c.font = Font(name="Arial", size=10)
            c.border = border

    # Nota
    ws.cell(row=5, column=1, value="Roles válidos: admin | rrhh | jefe | empleado")
    ws.cell(row=5, column=1).font = Font(italic=True, color="888888")

    path = os.path.join(EXPORT_FOLDER, "plantilla_empleados.xlsx")
    wb.save(path)
    return send_file(path, as_attachment=True, download_name="plantilla_empleados.xlsx")

# ── Probar conexion de correo ────────────────────────────

# ═══════════════════════════════════════════════════════════
#  DEPARTAMENTOS
# ═══════════════════════════════════════════════════════════
@app.route("/api/departamentos")
@login_required
def list_deptos():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM departamentos WHERE activo=1 ORDER BY nombre").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route("/api/departamentos", methods=["POST"])
@require_role("rrhh","admin")
def create_depto():
    data = request.json or {}
    if not data.get("nombre"):
        return jsonify(error="Nombre requerido"), 400
    conn = get_conn()
    conn.execute("INSERT INTO departamentos (nombre) VALUES (?)", (data["nombre"],))
    conn.commit(); conn.close()
    return jsonify(ok=True), 201

@app.route("/api/departamentos/<int:did>", methods=["PUT"])
@require_role("rrhh","admin")
def update_depto(did):
    data = request.json or {}
    conn = get_conn()
    conn.execute("UPDATE departamentos SET nombre=? WHERE id=?", (data.get("nombre",""), did))
    conn.commit(); conn.close()
    return jsonify(ok=True)

# ═══════════════════════════════════════════════════════════
#  SOLICITUDES
# ═══════════════════════════════════════════════════════════
@app.route("/api/solicitudes")
@login_required
def list_solicitudes():
    u = g.user
    conn = get_conn()
    q = """SELECT s.*, 
                  e.nombre||' '||e.apellido as empleado_nombre,
                  j.nombre||' '||j.apellido as jefe_nombre
           FROM solicitudes s
           JOIN usuarios e ON s.empleado_id=e.id
           LEFT JOIN usuarios j ON s.jefe_id=j.id
           WHERE 1=1"""
    params = []
    if u["rol"] == "empleado":
        q += " AND s.empleado_id=?"; params.append(u["id"])
    elif u["rol"] == "jefe":
        q += " AND s.jefe_id=?"; params.append(u["id"])

    estado = request.args.get("estado","")
    tipo   = request.args.get("tipo","")
    emp_id = request.args.get("empleado_id","")
    if estado: q += " AND s.estado=?"; params.append(estado)
    if tipo:   q += " AND s.tipo=?";   params.append(tipo)
    if emp_id and u["rol"] in ("rrhh","admin"):
        q += " AND s.empleado_id=?"; params.append(emp_id)

    q += " ORDER BY s.id DESC"
    rows = [dict(r) for r in conn.execute(q, params).fetchall()]
    conn.close()
    return jsonify(rows)

@app.route("/api/solicitudes/<int:sid>")
@login_required
def get_solicitud(sid):
    conn = get_conn()
    s = conn.execute(
        """SELECT s.*, e.nombre||' '||e.apellido as empleado_nombre,
                  j.nombre||' '||j.apellido as jefe_nombre
           FROM solicitudes s
           JOIN usuarios e ON s.empleado_id=e.id
           LEFT JOIN usuarios j ON s.jefe_id=j.id
           WHERE s.id=?""", (sid,)
    ).fetchone()
    conn.close()
    if not s: return jsonify(error="No encontrada"), 404
    s = dict(s)
    u = g.user
    if u["rol"] == "empleado" and s["empleado_id"] != u["id"]:
        return jsonify(error="Sin permisos"), 403
    return jsonify(s)

@app.route("/api/solicitudes", methods=["POST"])
@login_required
def create_solicitud():
    data = request.json or {}
    required = ["tipo","fecha_inicio","fecha_fin","dias"]
    for f in required:
        if not data.get(f):
            return jsonify(error=f"Campo requerido: {f}"), 400

    conn = get_conn()
    year  = datetime.date.today().year
    total = conn.execute("SELECT COUNT(*) FROM solicitudes WHERE codigo LIKE ?",
                         (f"SOL-{year}-%",)).fetchone()[0]
    codigo = f"SOL-{year}-{total+1:03d}"

    # Determinar jefe
    jefe_id = data.get("jefe_id") or g.user.get("jefe_id")

    conn.execute("""INSERT INTO solicitudes
        (codigo,tipo,fecha_inicio,fecha_fin,dias,hora_inicio,hora_fin,
         motivo,empleado_id,jefe_id)
        VALUES (?,?,?,?,?,?,?,?,?,?)""", (
        codigo, data["tipo"], data["fecha_inicio"], data["fecha_fin"],
        data["dias"], data.get("hora_inicio"), data.get("hora_fin"),
        data.get("motivo",""), g.user["id"], jefe_id
    ))
    sol_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]

    # Notificación al jefe — en app
    if jefe_id:
        conn.execute("""INSERT INTO notificaciones (usuario_id,titulo,mensaje,tipo)
            VALUES (?,?,?,?)""", (
            jefe_id,
            "Nueva solicitud pendiente",
            f"{g.user['nombre']} {g.user['apellido']} solicitó {data['tipo']} ({data['fecha_inicio']} al {data['fecha_fin']})",
            "warning"
        ))
    # Correo al jefe si flujo habilitado
    notif_cfg = load_config().get("notificaciones", {})
    if jefe_id and notif_cfg.get("nueva_solicitud_jefe", True):
        try:
            jefe = conn.execute("SELECT * FROM usuarios WHERE id=?", (jefe_id,)).fetchone()
            if jefe and jefe["email"]:
                sol_row = conn.execute("SELECT * FROM solicitudes WHERE id=?", (sol_id,)).fetchone()
                from email_service import email_solicitud_recibida
                email_solicitud_recibida(dict(g.user), dict(sol_row), jefe["email"])
        except Exception as ex:
            print(f"[EMAIL] Error notif jefe: {ex}")
    conn.commit()
    
    # Enviar correo al jefe si tiene email configurado
    if jefe_id:
        jefe = conn.execute("SELECT * FROM usuarios WHERE id=?", (jefe_id,)).fetchone()
        emp  = conn.execute("SELECT * FROM usuarios WHERE id=?", (g.user["id"],)).fetchone()
        sol  = conn.execute("SELECT * FROM solicitudes WHERE id=?", (sol_id,)).fetchone()
        if jefe and jefe["email"]:
            try:
                email_solicitud_recibida(dict(emp), dict(sol), jefe["email"])
            except Exception as ex:
                print(f"[EMAIL] Error al notificar jefe: {ex}")
    conn.close()
    return jsonify(ok=True, id=sol_id, codigo=codigo), 201

@app.route("/api/solicitudes/<int:sid>/estado", methods=["PATCH"])
@require_role("jefe","rrhh","admin")
def update_estado(sid):
    data  = request.json or {}
    nuevo = data.get("estado")
    if nuevo not in ("Aprobado","Rechazado","Pendiente"):
        return jsonify(error="Estado inválido"), 400

    conn = get_conn()
    s = conn.execute("SELECT * FROM solicitudes WHERE id=?", (sid,)).fetchone()
    if not s: conn.close(); return jsonify(error="No encontrada"), 404

    if g.user["rol"] == "jefe" and s["jefe_id"] != g.user["id"]:
        conn.close(); return jsonify(error="Sin permisos"), 403

    conn.execute("""UPDATE solicitudes SET estado=?, observaciones=?, revisado_en=datetime('now')
                    WHERE id=?""",
                 (nuevo, data.get("observaciones",""), sid))

    # Notificar al empleado — en la app
    obs = data.get("observaciones","")
    msg = f"Tu solicitud {s['codigo']} ({s['tipo']}) fue {nuevo.lower()}."
    if obs:
        msg += f" Observaciones: {obs}"
    conn.execute("""INSERT INTO notificaciones (usuario_id,titulo,mensaje,tipo)
        VALUES (?,?,?,?)""", (
        s["empleado_id"],
        f"Solicitud {nuevo}",
        msg,
        "success" if nuevo=="Aprobado" else "danger"
    ))
    conn.commit()

    # Enviar correo segun flujos configurados
    notif_cfg = load_config().get("notificaciones", {})
    emp = conn.execute("SELECT * FROM usuarios WHERE id=?", (s["empleado_id"],)).fetchone()
    if emp and emp["email"]:
        archivo_path = os.path.join(UPLOAD_FOLDER, s["archivo"]) if s["archivo"] else None
        try:
            if nuevo == "Aprobado" and notif_cfg.get("solicitud_aprobada_emp", True):
                email_aprobado(dict(emp), dict(s), obs, archivo_path)
            elif nuevo == "Rechazado" and notif_cfg.get("solicitud_rechazada_emp", True):
                email_rechazado(dict(emp), dict(s), obs)
        except Exception as ex:
            print(f"[EMAIL] Error notif empleado: {ex}")
    # Copia a RRHH si está configurado
    rrhh_email = notif_cfg.get("email_rrhh","")
    if rrhh_email and notif_cfg.get("copia_rrhh_aprobacion", False):
        try:
            from email_service import _send, _base_template
            cuerpo = f"<p>Solicitud {s['codigo']} de {emp['nombre']} {emp['apellido']} fue <strong>{nuevo}</strong>.</p>"
            if obs: cuerpo += f"<p>Observaciones: {obs}</p>"
            html = _base_template("#1A5FA8","📋",f"Copia: Solicitud {nuevo}",cuerpo)
            _send(rrhh_email, f"[PermisosRH] Copia — Solicitud {nuevo}: {s['codigo']}", html)
        except Exception as ex:
            print(f"[EMAIL] Error copia RRHH: {ex}")
    conn.close()
    return jsonify(ok=True)

@app.route("/api/solicitudes/<int:sid>/archivo", methods=["POST"])
@login_required
def upload_archivo(sid):
    if "file" not in request.files:
        return jsonify(error="Archivo requerido"), 400
    file = request.files["file"]
    if not file.filename:
        return jsonify(error="Nombre de archivo vacío"), 400
    if not allowed_file(file.filename):
        return jsonify(error="Tipo de archivo no permitido (ejecutables bloqueados)"), 400
    filename = f"SOL{sid}_{secure_filename(file.filename)}"
    filepath = os.path.join(UPLOAD_FOLDER, filename)
    file.save(filepath)
    size_kb = round(os.path.getsize(filepath) / 1024, 1)
    conn = get_conn()
    conn.execute("UPDATE solicitudes SET archivo=? WHERE id=?", (filename, sid))
    conn.commit(); conn.close()
    return jsonify(ok=True, filename=filename, size_kb=size_kb)

@app.route("/api/solicitudes/<int:sid>/archivo/descargar")
@login_required
def descargar_archivo(sid):
    conn = get_conn()
    s = conn.execute("SELECT archivo, empleado_id FROM solicitudes WHERE id=?", (sid,)).fetchone()
    conn.close()
    if not s or not s["archivo"]:
        return jsonify(error="Sin archivo adjunto"), 404
    u = g.user
    if u["rol"] == "empleado" and s["empleado_id"] != u["id"]:
        return jsonify(error="Sin permisos"), 403
    filepath = os.path.join(UPLOAD_FOLDER, s["archivo"])
    if not os.path.isfile(filepath):
        return jsonify(error="Archivo no encontrado en el servidor"), 404
    return send_file(filepath, as_attachment=True, download_name=s["archivo"])

# ── Exportar solicitudes a Excel ──────────────────────────
@app.route("/api/solicitudes/exportar/excel")
@require_role("jefe","rrhh","admin")
def exportar_excel():
    conn = get_conn()
    rows = conn.execute("""
        SELECT s.codigo, e.nombre||' '||e.apellido as empleado, e.cargo,
               s.tipo, s.fecha_inicio, s.fecha_fin, s.dias,
               j.nombre||' '||j.apellido as jefe, s.estado, s.motivo, s.observaciones
        FROM solicitudes s
        JOIN usuarios e ON s.empleado_id=e.id
        LEFT JOIN usuarios j ON s.jefe_id=j.id
        ORDER BY s.id DESC
    """).fetchall()
    conn.close()

    wb = openpyxl.Workbook()
    ws = wb.active; ws.title = "Solicitudes"
    blue = "1A5276"; blue_mid = "2E86C1"; blue_light = "D6EAF8"
    green_l = "D5F5E3"; red_l = "FDEDEC"; amber_l = "FEF9E7"
    thin = Side(style="thin", color="BDC3C7")
    border = Border(left=thin,right=thin,top=thin,bottom=thin)

    ws.merge_cells("A1:K1")
    ws["A1"] = f"REPORTE DE SOLICITUDES — {datetime.date.today().strftime('%d/%m/%Y')}"
    ws["A1"].font = Font(bold=True, size=13, color="FFFFFF", name="Arial")
    ws["A1"].fill = PatternFill("solid", fgColor=blue)
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.row_dimensions[1].height = 30

    headers = ["ID","Empleado","Cargo","Tipo","Fecha inicio","Fecha fin","Días","Jefe","Estado","Motivo","Observaciones"]
    for ci, h in enumerate(headers, 1):
        c = ws.cell(row=2, column=ci, value=h)
        c.font = Font(bold=True, color="FFFFFF", name="Arial", size=10)
        c.fill = PatternFill("solid", fgColor=blue_mid)
        c.alignment = Alignment(horizontal="center", vertical="center")
        c.border = border
    ws.row_dimensions[2].height = 24

    estado_colors = {"Aprobado":(green_l,"1E8449"),"Rechazado":(red_l,"C0392B"),"Pendiente":(amber_l,"B7770D")}
    for ri, row in enumerate(rows, 3):
        row = list(row)
        for ci, val in enumerate(row, 1):
            c = ws.cell(row=ri, column=ci, value=val)
            c.font = Font(name="Arial", size=10)
            c.alignment = Alignment(vertical="center", wrap_text=True)
            c.border = border
            c.fill = PatternFill("solid", fgColor="F2F3F4" if ri%2==0 else "FFFFFF")
        estado = row[8]
        bg, fg = estado_colors.get(estado, (blue_light, blue_mid))
        ec = ws.cell(row=ri, column=9)
        ec.font = Font(name="Arial", bold=True, size=10, color=fg)
        ec.fill = PatternFill("solid", fgColor=bg)
        ws.row_dimensions[ri].height = 20

    for i, w in enumerate([16,22,22,26,13,13,7,20,12,28,26], 1):
        ws.column_dimensions[get_column_letter(i)].width = w

    path = os.path.join(EXPORT_FOLDER, f"solicitudes_{datetime.date.today()}.xlsx")
    wb.save(path)
    return send_file(path, as_attachment=True,
                     download_name=f"solicitudes_{datetime.date.today()}.xlsx")

# ── Exportar usuarios a Excel ─────────────────────────────
@app.route("/api/usuarios/exportar/excel")
@require_role("rrhh","admin")
def exportar_usuarios():
    conn = get_conn()
    rows = conn.execute("""
        SELECT u.nombre, u.apellido, u.email, u.username, u.rol, u.cargo,
               d.nombre as depto, j.nombre||' '||j.apellido as jefe,
               u.telefono, u.dias_vacaciones,
               CASE u.activo WHEN 1 THEN 'Activo' ELSE 'Inactivo' END as estado
        FROM usuarios u
        LEFT JOIN departamentos d ON u.depto_id=d.id
        LEFT JOIN usuarios j ON u.jefe_id=j.id
        ORDER BY u.nombre
    """).fetchall()
    conn.close()

    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Empleados"
    thin = Side(style="thin", color="BDC3C7")
    border = Border(left=thin,right=thin,top=thin,bottom=thin)
    headers = ["Nombre","Apellido","Email","Username","Rol","Cargo","Departamento","Jefe directo","Teléfono","Días vacaciones","Estado"]
    for ci, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=ci, value=h)
        c.font = Font(bold=True, color="FFFFFF", name="Arial", size=10)
        c.fill = PatternFill("solid", fgColor="1A5276")
        c.alignment = Alignment(horizontal="center")
        c.border = border
        ws.column_dimensions[get_column_letter(ci)].width = 18

    for ri, row in enumerate(rows, 2):
        for ci, val in enumerate(list(row), 1):
            c = ws.cell(row=ri, column=ci, value=val)
            c.font = Font(name="Arial", size=10)
            c.border = border
            c.fill = PatternFill("solid", fgColor="F2F3F4" if ri%2==0 else "FFFFFF")

    path = os.path.join(EXPORT_FOLDER, "empleados.xlsx")
    wb.save(path)
    return send_file(path, as_attachment=True, download_name="empleados.xlsx")

# ═══════════════════════════════════════════════════════════
#  NOTIFICACIONES
# ═══════════════════════════════════════════════════════════
@app.route("/api/notificaciones")
@login_required
def list_notifs():
    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM notificaciones WHERE usuario_id=? ORDER BY id DESC LIMIT 50",
        (g.user["id"],)
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])

@app.route("/api/notificaciones/<int:nid>/leer", methods=["PATCH"])
@login_required
def mark_read(nid):
    conn = get_conn()
    conn.execute("UPDATE notificaciones SET leida=1 WHERE id=? AND usuario_id=?",
                 (nid, g.user["id"]))
    conn.commit(); conn.close()
    return jsonify(ok=True)

@app.route("/api/notificaciones/leer-todas", methods=["PATCH"])
@login_required
def mark_all_read():
    conn = get_conn()
    conn.execute("UPDATE notificaciones SET leida=1 WHERE usuario_id=?", (g.user["id"],))
    conn.commit(); conn.close()
    return jsonify(ok=True)


# ═══════════════════════════════════════════════════════════
#  CONFIGURACIÓN — correo y ajustes generales
# ═══════════════════════════════════════════════════════════
import db as _db_module
CONFIG_FILE = os.path.join(os.path.dirname(_db_module.DB_PATH), 'config_sistema.json')

def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            import json
            return json.load(open(CONFIG_FILE))
        except Exception:
            pass
    return {}

def save_config(data):
    import json
    cfg = load_config()
    cfg.update(data)
    json.dump(cfg, open(CONFIG_FILE, "w"), indent=2)

@app.route("/api/config/email")
@require_role("admin","rrhh")
def get_email_config():
    cfg = load_config()
    email = cfg.get("email", {})
    return jsonify(
        host       = email.get("host",""),
        port       = email.get("port", 587),
        user       = email.get("user",""),
        pas        = "••••••" if email.get("pass") else "",
        from_name  = email.get("from",""),
        configured = bool(email.get("host") and email.get("user") and email.get("pass")),
        **{"pass": "••••••" if email.get("pass") else ""}
    )

@app.route("/api/config/email", methods=["POST"])
@require_role("admin","rrhh")
def set_email_config():
    data = request.json or {}
    cfg  = load_config()
    email = cfg.get("email",{})
    if data.get("host"): email["host"] = data["host"]
    if data.get("port"): email["port"] = int(data["port"])
    if data.get("user"): email["user"] = data["user"]
    if data.get("pass") and not data["pass"].startswith("•"): email["pass"] = data["pass"]
    if data.get("from"): email["from"] = data["from"]
    email["tls"] = email.get("port", 587) in (587, 25)
    cfg["email"] = email
    save_config(cfg)
    _reload_email_config(email)
    return jsonify(ok=True)

def _reload_email_config(email):
    """Actualiza config_correo.py en caliente para que email_service lo use"""
    try:
        h  = str(email.get("host",""))
        p  = str(email.get("port", 587))
        t  = str(email.get("tls", True))
        u  = str(email.get("user",""))
        pw = str(email.get("pass",""))
        fr = str(email.get("from", u))
        cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config_correo.py")
        with open(cfg_path, "w") as f:
            f.write('SMTP_HOST = "' + h  + '"\n')
            f.write('SMTP_PORT = '  + p  + '\n')
            f.write('SMTP_TLS  = '  + t  + '\n')
            f.write('SMTP_USER = "' + u  + '"\n')
            f.write('SMTP_PASS = "' + pw + '"\n')
            f.write('SMTP_FROM = "' + fr + '"\n')
        import importlib, sys
        for mod in ["config_correo","email_service"]:
            if mod in sys.modules:
                importlib.reload(sys.modules[mod])
        print("[CONFIG] config_correo.py actualizado OK")
    except Exception as e:
        print(f"[CONFIG] Error actualizando config_correo.py: {e}")

@app.route("/api/config/email/test", methods=["POST"])
@require_role("admin","rrhh")
def test_email_config():
    try:
        from email_service import test_connection
        ok, msg = test_connection()
        return jsonify(ok=ok, mensaje=msg)
    except Exception as e:
        return jsonify(ok=False, mensaje=str(e))

@app.route("/api/config/email/send-test", methods=["POST"])
@require_role("admin","rrhh")
def send_test_email():
    data = request.json or {}
    to   = data.get("to","")
    if not to:
        return jsonify(error="Correo destino requerido"), 400
    try:
        from email_service import _send, _base_template
        html = _base_template("#1A5FA8","✅","Prueba de correo exitosa",
            f"<p>Hola,</p><p>El servidor de correo de <strong>PermisosRH</strong> está funcionando correctamente.</p><p>Este es un correo de prueba enviado desde la configuración del sistema.</p>")
        _send(to, "[PermisosRH] Correo de prueba", html)
        return jsonify(ok=True)
    except Exception as e:
        return jsonify(ok=False, error=str(e)), 500

@app.route("/api/config/email-status")
@login_required
def email_status_check():
    from email_service import email_configured
    return jsonify(configured=email_configured)


@app.route("/api/config/tema")
@login_required
def get_tema():
    cfg = load_config()
    return jsonify(cfg.get("tema", {"nombre":"Azul corporativo","primary":"#1A5FA8","primary_dark":"#0B3A6B","primary_light":"#EBF3FD"}))

@app.route("/api/config/tema", methods=["POST"])
@require_role("admin","rrhh")
def set_tema():
    data = request.json or {}
    cfg  = load_config()
    cfg["tema"] = {
        "nombre":       data.get("nombre","Personalizado"),
        "primary":      data.get("primary","#1A5FA8"),
        "primary_dark": data.get("primary_dark","#0B3A6B"),
        "primary_light":data.get("primary_light","#EBF3FD"),
    }
    save_config(cfg)
    return jsonify(ok=True)

@app.route("/api/config/notificaciones")
@require_role("admin","rrhh")
def get_notif_config():
    cfg = load_config()
    defaults = {
        "nueva_solicitud_jefe":    True,
        "solicitud_aprobada_emp":  True,
        "solicitud_rechazada_emp": True,
        "nueva_cuenta_empleado":   True,
        "recordatorio_saldo":      False,
        "copia_rrhh_aprobacion":   False,
        "email_rrhh":              "",
    }
    saved = cfg.get("notificaciones", {})
    defaults.update(saved)
    return jsonify(defaults)

@app.route("/api/config/notificaciones", methods=["POST"])
@require_role("admin","rrhh")
def set_notif_config():
    data = request.json or {}
    cfg  = load_config()
    cfg["notificaciones"] = data
    save_config(cfg)
    return jsonify(ok=True)

@app.route("/api/config/empresa")
@login_required
def get_empresa():
    cfg = load_config()
    return jsonify(cfg.get("empresa", {"nombre":"Mi Empresa","slogan":"","url":"http://localhost:5050"}))

@app.route("/api/config/empresa", methods=["POST"])
@require_role("admin","rrhh")
def set_empresa():
    data = request.json or {}
    cfg  = load_config()
    cfg["empresa"] = {
        "nombre": data.get("nombre","Mi Empresa"),
        "slogan": data.get("slogan",""),
        "url":    data.get("url","http://localhost:5050"),
    }
    save_config(cfg)
    return jsonify(ok=True)

# ═══════════════════════════════════════════════════════════
#  REPORTES / DASHBOARD
# ═══════════════════════════════════════════════════════════
@app.route("/api/reportes/resumen")
@login_required
def resumen():
    u = g.user
    conn = get_conn()
    year = datetime.date.today().year
    base = f"SELECT COUNT(*) FROM solicitudes WHERE strftime('%Y',fecha_inicio)='{year}'"
    if u["rol"] == "empleado":
        filt = f" AND empleado_id={u['id']}"
    elif u["rol"] == "jefe":
        filt = f" AND jefe_id={u['id']}"
    else:
        filt = ""

    total     = conn.execute(base+filt).fetchone()[0]
    pendientes= conn.execute(base+filt+" AND estado='Pendiente'").fetchone()[0]
    aprobadas = conn.execute(base+filt+" AND estado='Aprobado'").fetchone()[0]
    rechazadas= conn.execute(base+filt+" AND estado='Rechazado'").fetchone()[0]
    dias_tot  = conn.execute(
        f"SELECT COALESCE(SUM(dias),0) FROM solicitudes WHERE estado='Aprobado' AND strftime('%Y',fecha_inicio)='{year}'{filt}"
    ).fetchone()[0]

    # Vacaciones disponibles (solo para empleado)
    vac_asig = u.get("dias_vacaciones", 15)
    vac_usadas = conn.execute(
        f"SELECT COALESCE(SUM(dias),0) FROM solicitudes WHERE empleado_id={u['id']} AND tipo='Vacaciones' AND estado='Aprobado' AND strftime('%Y',fecha_inicio)='{year}'"
    ).fetchone()[0]

    # Por tipo
    tipos = conn.execute(
        f"""SELECT tipo, COUNT(*) as n, COALESCE(SUM(dias),0) as dias
            FROM solicitudes WHERE strftime('%Y',fecha_inicio)='{year}'{filt}
            GROUP BY tipo ORDER BY n DESC"""
    ).fetchall()

    conn.close()
    return jsonify(
        total=total, pendientes=pendientes, aprobadas=aprobadas,
        rechazadas=rechazadas, dias_otorgados=float(dias_tot),
        vac_asignadas=vac_asig, vac_usadas=float(vac_usadas),
        vac_disponibles=vac_asig-float(vac_usadas),
        por_tipo=[dict(r) for r in tipos]
    )

# ── Servir el frontend ─────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

@app.route("/", defaults={"path": ""})
@app.route("/<path:path>")
def frontend(path):
    if path and path.startswith("api"):
        from flask import abort
        abort(404)
    target = os.path.join(BASE_DIR, path) if path else None
    if path and target and os.path.isfile(target):
        return send_from_directory(BASE_DIR, path)
    index_path = os.path.join(BASE_DIR, "index.html")
    if not os.path.isfile(index_path):
        return f"index.html no encontrado en {BASE_DIR}", 500
    return send_from_directory(BASE_DIR, "index.html")

# ── Main ───────────────────────────────────────────────────
if __name__ == "__main__":
    init_db()
    port = int(os.environ.get("PORT", 5050))
    print(f"""
╔══════════════════════════════════════════════╗
║   PermisosRH — Servidor iniciado             ║
║   http://localhost:{port}                       ║
║                                              ║
║   Usuarios demo:                             ║
║   admin / Admin2024!   → Administrador       ║
║   lherrera / Rrhh2024! → RRHH               ║
║   arodriguez / Jefe2024! → Jefe             ║
║   cmendoza / Emp2024!  → Empleado            ║
╚══════════════════════════════════════════════╝
    """)
    app.run(host="0.0.0.0", port=port, debug=False, use_reloader=False)
