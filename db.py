"""
PermisosRH — Base de datos SQLite con Flask
"""
import sqlite3, os, datetime
from werkzeug.security import generate_password_hash as _gph
def generate_password_hash(pw): return _gph(pw, method="pbkdf2:sha256")

# En Railway usa /data/ (volumen persistente). En local usa la carpeta del proyecto.
_DATA_DIR = os.environ.get('RAILWAY_VOLUME_MOUNT_PATH', os.path.dirname(os.path.abspath(__file__)))
DB_PATH   = os.path.join(_DATA_DIR, 'permisosrh.db')
_UPLOAD_DIR = os.path.join(_DATA_DIR, 'archivos_adjuntos')
_EXPORT_DIR = os.path.join(_DATA_DIR, 'exportaciones')
os.makedirs(_UPLOAD_DIR, exist_ok=True)
os.makedirs(_EXPORT_DIR, exist_ok=True)

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn

def init_db():
    conn = get_conn()
    c = conn.cursor()

    c.executescript("""
    CREATE TABLE IF NOT EXISTS departamentos (
        id   INTEGER PRIMARY KEY AUTOINCREMENT,
        nombre TEXT NOT NULL UNIQUE,
        activo INTEGER DEFAULT 1
    );

    CREATE TABLE IF NOT EXISTS usuarios (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        nombre      TEXT NOT NULL,
        apellido    TEXT NOT NULL,
        email       TEXT NOT NULL UNIQUE,
        username    TEXT NOT NULL UNIQUE,
        password    TEXT NOT NULL,
        rol         TEXT NOT NULL DEFAULT 'empleado',  -- empleado|jefe|rrhh|admin
        cargo       TEXT,
        depto_id    INTEGER REFERENCES departamentos(id),
        jefe_id     INTEGER REFERENCES usuarios(id),
        telefono    TEXT,
        activo      INTEGER DEFAULT 1,
        dias_vacaciones INTEGER DEFAULT 15,
        creado_en   TEXT DEFAULT (datetime('now'))
    );

    CREATE TABLE IF NOT EXISTS solicitudes (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        codigo       TEXT NOT NULL UNIQUE,
        tipo         TEXT NOT NULL,
        fecha_inicio TEXT NOT NULL,
        fecha_fin    TEXT NOT NULL,
        dias         REAL NOT NULL,
        hora_inicio  TEXT,
        hora_fin     TEXT,
        motivo       TEXT,
        estado       TEXT NOT NULL DEFAULT 'Pendiente',
        observaciones TEXT,
        archivo      TEXT,
        empleado_id  INTEGER NOT NULL REFERENCES usuarios(id),
        jefe_id      INTEGER REFERENCES usuarios(id),
        creado_en    TEXT DEFAULT (datetime('now')),
        revisado_en  TEXT
    );

    CREATE TABLE IF NOT EXISTS notificaciones (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        usuario_id INTEGER NOT NULL REFERENCES usuarios(id),
        titulo     TEXT NOT NULL,
        mensaje    TEXT NOT NULL,
        leida      INTEGER DEFAULT 0,
        tipo       TEXT DEFAULT 'info',
        creado_en  TEXT DEFAULT (datetime('now'))
    );
    """)

    # Datos semilla si la BD está vacía
    count = c.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]
    if count == 0:
        _seed(c)

    conn.commit()
    conn.close()

def _seed(c):
    # Departamentos
    deptos = ["Sistemas", "Recursos Humanos", "Contabilidad", "Operaciones", "Gerencia"]
    for d in deptos:
        c.execute("INSERT INTO departamentos (nombre) VALUES (?)", (d,))

    # Usuarios iniciales
    users = [
        # nombre, apellido, email, username, password, rol, cargo, depto_id, jefe_id
        ("Admin",   "Sistema",   "admin@empresa.com",    "admin",    "Admin2024!",  "admin",    "Administrador",          5, None),
        ("Luis",    "Herrera",   "luis@empresa.com",     "lherrera", "Rrhh2024!",   "rrhh",     "Director de RRHH",       2, None),
        ("Ana",     "Rodríguez", "ana@empresa.com",      "arodriguez","Jefe2024!",   "jefe",     "Gerente de Sistemas",    1, 2),
        ("Marcela", "Torres",    "marcela@empresa.com",  "mtorres",  "Jefe2024!",   "jefe",     "Coordinadora Operativa", 4, 2),
        ("Carlos",  "Mendoza",   "carlos@empresa.com",   "cmendoza", "Emp2024!",    "empleado", "Analista de Sistemas",   1, 3),
        ("Sofía",   "Vargas",    "sofia@empresa.com",    "svargas",  "Emp2024!",    "empleado", "Contadora",              3, 2),
        ("Diego",   "Lara",      "diego@empresa.com",    "dlara",    "Emp2024!",    "empleado", "Diseñador UX",           1, 3),
        ("Patricia","Ríos",      "patricia@empresa.com", "prios",    "Emp2024!",    "empleado", "Asistente RRHH",         2, 2),
        ("Roberto", "Nieto",     "roberto@empresa.com",  "rnieto",   "Emp2024!",    "empleado", "Jefe de Proyectos",      1, 3),
    ]
    for u in users:
        c.execute("""INSERT INTO usuarios
            (nombre,apellido,email,username,password,rol,cargo,depto_id,jefe_id)
            VALUES (?,?,?,?,?,?,?,?,?)""",
            (u[0],u[1],u[2],u[3], generate_password_hash(u[4]),u[5],u[6],u[7],u[8]))

    # Solicitudes de ejemplo
    solicitudes = [
        (1,"Vacaciones",       "2026-06-20","2026-06-24",5, None,None,"Descanso familiar","Pendiente", None,5,3),
        (2,"Permiso por horas","2026-06-17","2026-06-17",0.5,"08:00","10:00","Cita médica","Aprobado","Autorizado",5,3),
        (3,"Licencia médica",  "2026-06-05","2026-06-06",2, None,None,"Gripa","Aprobado","Con soporte",5,3),
        (4,"Permiso remunerado","2026-05-15","2026-05-15",1,None,None,"Diligencia personal","Rechazado","Sin justificación suficiente",5,3),
        (5,"Vacaciones",       "2026-03-10","2026-03-14",5, None,None,"Semana santa","Aprobado",None,5,3),
        (6,"Licencia médica",  "2026-06-25","2026-06-26",2, None,None,"Odontología","Pendiente",None,6,2),
        (7,"Vacaciones",       "2026-07-01","2026-07-05",5, None,None,"Vacaciones mitad año","Pendiente",None,7,3),
        (8,"Permiso por horas","2026-06-24","2026-06-24",0.5,"15:00","17:00","Trámite banco","Pendiente",None,8,4),
    ]
    year = datetime.date.today().year
    for i,s in enumerate(solicitudes,1):
        codigo = f"SOL-{year}-{i:03d}"
        c.execute("""INSERT INTO solicitudes
            (codigo,tipo,fecha_inicio,fecha_fin,dias,hora_inicio,hora_fin,
             motivo,estado,observaciones,empleado_id,jefe_id)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (codigo,s[1],s[2],s[3],s[4],s[5],s[6],s[7],s[8],s[9],s[10],s[11]))
