import csv
import hashlib
import io
import json
import os
import re
import secrets
import string
import threading
import time
from contextlib import contextmanager
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, HTTPException
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, Field

app = FastAPI()

# ---------- File management ----------
DATA_FILE = Path(__file__).with_name("sms_institute.json")
LOCK = threading.Lock()   # one request at a time reads/writes the file

OTP_VALID_SECONDS = 300
OTP_RESEND_SECONDS = 30
OTP_MAX_ATTEMPTS = 3
SESSION_SECONDS = 3600

def empty_db():
    return {"staff": {},      # {staff_id: {name, phone, role}}
            "students": {},   # {student_id: student}
            "courses": [],    # courses offered by the institute
            "branches": [],   # branches offered by the institute
            "combined": {},   # combined classes: {id: {name, courses, batch, branch, ...}}
            "alumni": {},     # students whose course ended: {student_id: record}
            "classes": {},    # {"course|batch|branch": {lecturer_id, mentor_id}}
            "otps": {},       # {"role:phone": otp record}
            "sessions": {}}   # {token_hash: {role, user_id, expires}}

def load_data():
    if not DATA_FILE.exists():
        return empty_db()
    with DATA_FILE.open("r", encoding="utf-8") as f:
        db = json.load(f)
    if "branches" not in db:   # data saved before branches existed
        db["branches"] = sorted({st["details"][2] for st in db["students"].values()})
    db.setdefault("combined", {})
    db.setdefault("alumni", {})
    return db

def save_data(db):
    # write to a temp file first, so a crash cannot leave a half-written data file
    tmp = DATA_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(db, f, indent=4, ensure_ascii=False)
    os.replace(tmp, DATA_FILE)

@contextmanager
def database():
    """Read the file, let the caller use or change the data, save if it changed."""
    with LOCK:
        db = load_data()
        before = json.dumps(db, sort_keys=True)
        auto_split(db)
        yield db
        if json.dumps(db, sort_keys=True) != before:
            save_data(db)

# ---------- Models ----------
Text = Annotated[str, Field(min_length=1)]
Phone = Annotated[str, Field(pattern=r"^[6-9][0-9]{9}$")]

class Role(str, Enum):
    ADMIN = "admin"
    LECTURER = "lecturer"
    MENTOR = "mentor"
    STUDENT = "student"

class Category(str, Enum):
    EXAM = "Exam"
    QUIZ = "Quiz"

class Status(str, Enum):
    PRESENT = "Present"
    ABSENT = "Absent"

class Person(BaseModel):
    full_name: Text
    ph_num: Phone

class NewStaff(Person):
    role: Role
    branch: str = ""   # required for lecturer and mentor

class ClassInfo(BaseModel):
    course: Text
    batch_number: int = Field(..., gt=0)
    branch: Text

class Assignment(ClassInfo):
    lecturer_id: Text
    mentor_id: Text

class StudentRegister(Person):
    student_id: Text
    batch_number: int
    branch: Text

class Attendance(BaseModel):
    student_id: Text
    day: date
    status: Status

class Marks(BaseModel):
    student_id: Text
    category: Category
    title: Text
    marks: float = Field(..., ge=0, le=100)

# ---------- Helpers ----------
PREFIX = {"admin": "ADM", "lecturer": "LEC", "mentor": "MEN", "student": "STU",
          "combined": "CMB"}

def say(message: str, ok: bool = True, **extra):
    """Every action replies with ok (did it work?) and a message."""
    return {"ok": ok, "message": message, **extra}

def new_id(role: str, existing: dict) -> str:
    """Alphanumeric ID such as ADM7K2Q9X or STU4M8ZP1."""
    chars = string.ascii_uppercase + string.digits
    while True:
        user_id = PREFIX[role] + "".join(secrets.choice(chars) for _ in range(6))
        if user_id not in existing:
            return user_id

def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()

def clean(text: str) -> str:
    return " ".join(text.split())

def class_key(course: str, batch: int, branch: str) -> str:
    return f"{course}|{batch}|{clean(branch).upper()}"

def key_of(student: dict) -> str:
    return class_key(*student["details"])

def combined_for(db: dict, course: str, batch, branch: str):
    """The active combined class that covers this course, batch and branch."""
    for cid, c in db["combined"].items():
        if (c["status"] == "Active" and course in c["courses"]
                and c["batch"] == int(batch) and c["branch"] == branch):
            return cid, c
    return None, None

def combined_of(db: dict, student: dict):
    return combined_for(db, *student["details"])

def effective_staff(db: dict, student: dict) -> dict:
    """Lecturer and mentor of a student: the combined class's while it is active."""
    _, combined = combined_of(db, student)
    return combined or db["classes"].get(key_of(student), {})

def auto_split(db: dict):
    """Split combined classes whose end date has passed."""
    today = date.today().isoformat()
    for c in db["combined"].values():
        if c["status"] == "Active" and c["end"] and c["end"] < today:
            c["status"], c["split_on"] = "Split", c["end"]

def find_user(db: dict, role: str, phone: str):
    """Return (user_id, user) with this role and phone number, or (None, None)."""
    users = db["students"] if role == "student" else db["staff"]
    for user_id, user in users.items():
        if user.get("phone") == phone and (role == "student" or user["role"] == role):
            return user_id, user
    return None, None

def first_admin_id(db: dict):
    """The first admin is the earliest admin record."""
    return next((i for i, p in db["staff"].items() if p["role"] == "admin"), None)

def add_staff_record(db: dict, role: str, name: str, phone: str, branch=None):
    staff_id = new_id(role, db["staff"])
    db["staff"][staff_id] = {"staff_user_id": staff_id, "role": role,
                             "name": clean(name), "phone": phone, "branch": branch}
    return db["staff"][staff_id]

def profile(db: dict, s: dict):
    """A student's record, with lecturer/mentor names and attendance percentage."""
    course, batch, branch = s["details"]   # unpack (JSON stores a tuple as a list)
    assigned = effective_staff(db, s)
    comb = combined_of(db, s)[1]
    days = list(s["attendance"].values())
    percent = round(100 * days.count("Present") / len(days), 1) if days else None
    def staff_name(field):
        person = db["staff"].get(assigned.get(field))
        return person["name"] if person else None
    return {**s, "details": {"course": course, "batch_number": batch, "branch": branch},
            "attendance_percent": percent,
            "combined": ({"name": comb["name"], "start": comb["start"], "end": comb["end"],
                          "courses": comb["courses"]} if comb else None),
            "lecturer": staff_name("lecturer_id"), "mentor": staff_name("mentor_id")}

def send_otp(phone: str, otp: str):
    # DEMO ONLY: prints to the server terminal. Replace with an SMS provider.
    print(f"OTP for {phone}: {otp} (valid for 5 minutes)", flush=True)

# ---------- Homepages ----------
def admin_page(db: dict, admin_id: str):
    return {"title": f"Admin Homepage: {db['staff'][admin_id]['name']}",
            "is_first": admin_id == first_admin_id(db),
            "staff": list(db["staff"].values()),
            "courses": db["courses"],
            "branches": db["branches"],
            "students": [profile(db, s) for s in db["students"].values()],
            "classes": class_list(db),
            "alumni": list(db["alumni"].values()),
            "combined": [{**c, "students": sum(combined_of(db, s)[0] == cid
                                               for s in db["students"].values())}
                         for cid, c in db["combined"].items()]}

def class_list(db: dict):
    """Every class that has students or an assignment."""
    keys = {key_of(s) for s in db["students"].values()} | set(db["classes"])
    rows = []
    for key in sorted(keys):
        course, batch, branch = key.split("|", 2)
        assigned = db["classes"].get(key, {})
        rows.append({"course": course, "batch_number": int(batch), "branch": branch,
                     "lecturer_id": assigned.get("lecturer_id"),
                     "mentor_id": assigned.get("mentor_id"),
                     "students": sum(key_of(s) == key for s in db["students"].values()),
                     "combined": (combined_for(db, course, batch, branch)[1] or {}).get("name")})
    return rows

def teaching_page(db: dict, role: str, staff_id: str):
    """Homepage of a lecturer or mentor: the same view, only their own classes."""
    classes = []
    for key, assigned in sorted(db["classes"].items()):
        if assigned.get(f"{role}_id") != staff_id:
            continue
        course, batch, branch = key.split("|", 2)
        students = [profile(db, s) for s in db["students"].values()
                    if s["registered"] and key_of(s) == key and not combined_of(db, s)[0]]
        classes.append({"name": f"{course} | Batch {batch} | {branch}", "students": students})
    for cid, c in db["combined"].items():
        if c["status"] == "Active" and c.get(f"{role}_id") == staff_id:
            members = [profile(db, s) for s in db["students"].values()
                       if s["registered"] and combined_of(db, s)[0] == cid]
            classes.append({"name": f"Combined: {c['name']} | Batch {c['batch']} | "
                                    f"{c['branch']} ({' + '.join(c['courses'])})",
                            "students": members})
    return {"title": f"{role.title()} Homepage: {db['staff'][staff_id]['name']}",
            "classes": classes}

def homepage_for(db: dict, role: str, user_id: str):
    if role == "admin":
        return admin_page(db, user_id)
    if role == "student":
        return profile(db, db["students"][user_id])
    return teaching_page(db, role, user_id)

def own_student(db: dict, role: str, staff_id: str, student_id: str):
    """The student, only if registered and in a class assigned to this staff member."""
    student = db["students"].get(student_id)
    if (student and student["registered"]
            and effective_staff(db, student).get(f"{role}_id") == staff_id):
        return student
    raise HTTPException(403, "This student is not in your classes")

# ---------- Access control ----------
token_header = APIKeyHeader(name="X-Token", auto_error=False)

def current_user(token: Annotated[str | None, Depends(token_header)]):
    if token:
        with database() as db:
            session = db["sessions"].get(digest(token))
        if session and session["expires"] > time.time():
            return session
    raise HTTPException(401, "Please login first")

def logged_in(role: str):
    def check(user: Annotated[dict, Depends(current_user)]) -> str:
        if user["role"] != role:
            raise HTTPException(403, "Not allowed")
        return user["user_id"]
    return check

AdminID = Annotated[str, Depends(logged_in("admin"))]
LecturerID = Annotated[str, Depends(logged_in("lecturer"))]
MentorID = Annotated[str, Depends(logged_in("mentor"))]
StudentID = Annotated[str, Depends(logged_in("student"))]

# ---------- Common ----------
@app.get("/")
def display():
    return "Student Management System"

# ---------- Login with phone + OTP ----------
@app.post("/{role}/login/request-otp")
def request_otp(role: Role, ph_num: Annotated[str, Form()]):
    with database() as db:
        if find_user(db, role.value, ph_num)[0] is None:
            return say("User not found. Check your role and phone number", ok=False)
        key = f"{role.value}:{ph_num}"
        old = db["otps"].get(key)
        now = time.time()
        if old and now - old["sent_at"] < OTP_RESEND_SECONDS:
            return say("OTP already sent, please wait 30 seconds", ok=False)
        otp = f"{secrets.randbelow(1_000_000):06d}"
        db["otps"][key] = {"otp_hash": digest(otp), "sent_at": now, "attempts": 0}
    send_otp(ph_num, otp)
    return say("OTP sent to your phone number")

@app.post("/{role}/login/verify-otp")
def verify_otp(role: Role,
               ph_num: Annotated[str, Form()],
               otp: Annotated[str, Form()]):
    with database() as db:
        key = f"{role.value}:{ph_num}"
        record = db["otps"].get(key)
        now = time.time()
        if record is None or now - record["sent_at"] > OTP_VALID_SECONDS:
            return say("OTP expired or not requested", ok=False)
        if record["attempts"] >= OTP_MAX_ATTEMPTS:
            return say("Too many wrong attempts, request a new OTP", ok=False)
        if not secrets.compare_digest(record["otp_hash"], digest(otp)):
            record["attempts"] += 1
            return say("Wrong OTP", ok=False)

        del db["otps"][key]   # an OTP works only once
        user_id, user = find_user(db, role.value, ph_num)
        if user is None:
            return say("User not found", ok=False)

        db["sessions"] = {k: v for k, v in db["sessions"].items() if v["expires"] > now}
        token = secrets.token_urlsafe(32)
        db["sessions"][digest(token)] = {"role": role.value, "user_id": user_id,
                                         "expires": now + SESSION_SECONDS}
        return say(f"Welcome back, {user['name']}!", user_id=user_id, token=token,
                   homepage=homepage_for(db, role.value, user_id))

@app.post("/logout", dependencies=[Depends(current_user)])
def logout(token: Annotated[str, Depends(token_header)]):
    with database() as db:
        db["sessions"].pop(digest(token), None)
    return say("Logged out successfully")

# ---------- Registration ----------
@app.post("/admin/register")
def register_first_admin(form: Annotated[Person, Form()]):
    with database() as db:
        if any(p["role"] == "admin" for p in db["staff"].values()):
            return say("An admin already exists. Ask an admin to add you", ok=False)
        admin = add_staff_record(db, "admin", form.full_name, form.ph_num)
        return say("Admin registered", admin=admin)

@app.post("/student/register")
def register_student(form: Annotated[StudentRegister, Form()]):
    student_id = form.student_id.strip().upper()
    with database() as db:
        student = db["students"].get(student_id)
        if student is None or student["details"][1:] != [form.batch_number,
                                                        clean(form.branch).upper()]:
            return say("Your registration is Invalid, Please contact Admin", ok=False)
        if student["registered"]:
            return say("You are already registered, Please Login", ok=False)
        if phone_in_use(db, form.ph_num):
            return say("Phone number already registered", ok=False)
        student.update(name=clean(form.full_name), phone=form.ph_num, registered=True)
        return say("🤩 Welcome to Student Management System! 🎊",
                   profile=profile(db, student))

# ---------- Admin: staff ----------
@app.get("/admin/homepage")
def admin_homepage(admin_id: AdminID):
    with database() as db:
        return admin_page(db, admin_id)

@app.post("/admin/staff")
def add_staff(admin_id: AdminID, form: Annotated[NewStaff, Form()]):
    if form.role == Role.STUDENT:
        return say("Students are added under Students", ok=False)
    with database() as db:
        if any(p["phone"] == form.ph_num for p in db["staff"].values()):
            return say("A staff member already has this phone number", ok=False)
        branch = None
        if form.role != Role.ADMIN:
            branch = clean(form.branch).upper()
            if branch not in db["branches"]:
                return say("Please choose the branch this staff member belongs to", ok=False)
        person = add_staff_record(db, form.role.value, form.full_name, form.ph_num, branch)
        return say(f"{form.role.value.title()} added", staff=person)

@app.delete("/admin/staff/{staff_id}")
def remove_staff(admin_id: AdminID, staff_id: str):
    with database() as db:
        if staff_id == admin_id:
            return say("You cannot remove yourself", ok=False)
        if staff_id == first_admin_id(db):
            return say("The first admin cannot be removed", ok=False)
        person = db["staff"].pop(staff_id, None)
        if person is None:
            return say("Staff member not found", ok=False)
        for assigned in [*db["classes"].values(), *db["combined"].values()]:
            for field in ("lecturer_id", "mentor_id"):
                if assigned.get(field) == staff_id:
                    assigned[field] = None
        db["otps"].pop(f"{person['role']}:{person['phone']}", None)
        db["sessions"] = {k: v for k, v in db["sessions"].items()
                          if v["user_id"] != staff_id}
        return say(f"{person['name']} removed")

@app.post("/admin/staff/{staff_id}/branch")
def change_staff_branch(admin_id: AdminID, staff_id: str, branch: Annotated[str, Form()]):
    """Move a lecturer or mentor to another branch; they leave their old branch's classes."""
    name = clean(branch).upper()
    with database() as db:
        person = db["staff"].get(staff_id)
        if person is None or person["role"] == "admin":
            return say("Only a lecturer or mentor has a branch", ok=False)
        if name not in db["branches"]:
            return say("Please choose a branch from the list", ok=False)
        person["branch"] = name
        removed = 0
        for key, assigned in db["classes"].items():
            if key.split("|", 2)[2] != name and assigned.get(f"{person['role']}_id") == staff_id:
                assigned[f"{person['role']}_id"] = None
                removed += 1
        for c in db["combined"].values():
            if (c["status"] == "Active" and c["branch"] != name
                    and c.get(f"{person['role']}_id") == staff_id):
                c[f"{person['role']}_id"] = None
                removed += 1
        note = f". Removed from {removed} class(es) of the old branch" if removed else ""
        return say(f"{person['name']} moved to branch {name}" + note)

# ---------- Admin: profile of the first admin ----------
def first_admin(admin_id: AdminID) -> str:
    with database() as db:
        if admin_id != first_admin_id(db):
            raise HTTPException(403, "Only the first admin can do this")
    return admin_id

FirstAdminID = Annotated[str, Depends(first_admin)]

def used_by_other_staff(db: dict, phone: str, my_id: str) -> bool:
    return any(p["phone"] == phone and i != my_id for i, p in db["staff"].items())

@app.post("/admin/profile/name")
def change_my_name(admin_id: FirstAdminID, name: Annotated[str, Form()]):
    name = clean(name)
    if not name:
        return say("Name cannot be empty", ok=False)
    with database() as db:
        db["staff"][admin_id]["name"] = name
        return say("Name updated")

@app.post("/admin/profile/phone/request-otp")
def request_phone_change(admin_id: FirstAdminID,
                         new_phone: Annotated[str, Form(pattern=r"^[6-9][0-9]{9}$")]):
    """Step 1: send an OTP to the NEW number. The number changes only after step 2."""
    with database() as db:
        if new_phone == db["staff"][admin_id]["phone"]:
            return say("This is already your number", ok=False)
        if used_by_other_staff(db, new_phone, admin_id):
            return say("Another staff member already uses this number", ok=False)
        key = f"phonechange:{admin_id}"
        old = db["otps"].get(key)
        now = time.time()
        if old and now - old["sent_at"] < OTP_RESEND_SECONDS:
            return say("OTP already sent, please wait 30 seconds", ok=False)
        otp = f"{secrets.randbelow(1_000_000):06d}"
        db["otps"][key] = {"otp_hash": digest(otp), "sent_at": now, "attempts": 0,
                           "new_phone": new_phone}
    send_otp(new_phone, otp)
    return say("OTP sent to the new number")

@app.post("/admin/profile/phone/verify")
def verify_phone_change(admin_id: FirstAdminID,
                        token: Annotated[str, Depends(token_header)],
                        otp: Annotated[str, Form()]):
    """Step 2: enter the OTP. Other logins of this account end; this one stays."""
    with database() as db:
        key = f"phonechange:{admin_id}"
        record = db["otps"].get(key)
        now = time.time()
        if record is None or now - record["sent_at"] > OTP_VALID_SECONDS:
            return say("OTP expired or not requested", ok=False)
        if record["attempts"] >= OTP_MAX_ATTEMPTS:
            return say("Too many wrong attempts, request a new OTP", ok=False)
        if not secrets.compare_digest(record["otp_hash"], digest(otp)):
            record["attempts"] += 1
            return say("Wrong OTP", ok=False)
        new_phone = record["new_phone"]
        del db["otps"][key]
        if used_by_other_staff(db, new_phone, admin_id):
            return say("Another staff member now uses this number", ok=False)
        me = db["staff"][admin_id]
        db["otps"].pop(f"admin:{me['phone']}", None)
        me["phone"] = new_phone
        mine = digest(token)
        db["sessions"] = {k: v for k, v in db["sessions"].items()
                          if v["user_id"] != admin_id or k == mine}
        return say(f"Phone number changed to {new_phone}")

# ---------- Admin: courses ----------
@app.post("/admin/courses")
def add_course(admin_id: AdminID, course: Annotated[str, Form()]):
    name = clean(course)
    with database() as db:
        if not name or "|" in name:
            return say("Enter a course name without the | character", ok=False)
        if name.lower() in (c.lower() for c in db["courses"]):
            return say("Course already exists", ok=False)
        db["courses"].append(name)
        return say(f"Course '{name}' added")

@app.post("/admin/courses/delete")
def delete_course(admin_id: AdminID, course: Annotated[str, Form()]):
    with database() as db:
        if course not in db["courses"]:
            return say("Course not found", ok=False)
        for c in db["combined"].values():
            if c["status"] == "Active" and course in c["courses"]:
                return say(f"Split the combined class '{c['name']}' first", ok=False)
        count = sum(s["details"][0] == course for s in db["students"].values())
        if count:
            return say(f"Move or remove the {count} student(s) on this course first",
                       ok=False)
        db["courses"].remove(course)
        db["classes"] = {k: v for k, v in db["classes"].items()
                         if k.split("|")[0] != course}
        return say(f"Course '{course}' deleted")

# ---------- Admin: branches ----------
@app.get("/branches")
def list_branches():
    """Public: students need the list before they can log in to register."""
    with database() as db:
        return {"branches": db["branches"]}

@app.post("/admin/branches")
def add_branch(admin_id: AdminID, branch: Annotated[str, Form()]):
    name = clean(branch).upper()
    with database() as db:
        if not name or "|" in name:
            return say("Enter a branch name without the | character", ok=False)
        if name in db["branches"]:
            return say("Branch already exists", ok=False)
        db["branches"].append(name)
        return say(f"Branch '{name}' added")

@app.post("/admin/branches/delete")
def delete_branch(admin_id: AdminID, branch: Annotated[str, Form()]):
    with database() as db:
        if branch not in db["branches"]:
            return say("Branch not found", ok=False)
        for c in db["combined"].values():
            if c["status"] == "Active" and c["branch"] == branch:
                return say(f"Split the combined class '{c['name']}' first", ok=False)
        count = (sum(st["details"][2] == branch for st in db["students"].values())
                 + sum(p.get("branch") == branch for p in db["staff"].values()))
        if count:
            return say(f"Remove the {count} student(s)/staff on this branch first", ok=False)
        db["branches"].remove(branch)
        db["classes"] = {k: v for k, v in db["classes"].items()
                         if k.split("|", 2)[2] != branch}
        return say(f"Branch '{branch}' deleted")

# ---------- Admin: students and classes ----------
@app.post("/admin/students")
def add_student(admin_id: AdminID, form: Annotated[ClassInfo, Form()]):
    with database() as db:
        if form.course not in db["courses"]:
            return say("Please choose a course from the list", ok=False)
        if clean(form.branch).upper() not in db["branches"]:
            return say("Please choose a branch from the list", ok=False)
        student_id = new_id("student", {**db["students"], **db["alumni"]})
        db["students"][student_id] = {
            "student_user_id": student_id, "registered": False,
            "name": None, "phone": None,
            "details": (form.course, form.batch_number, clean(form.branch).upper()),  # tuple
            "attendance": {},      # {"2026-12-18": "Present"}
            "Exam": {}, "Quiz": {},
            "remarks": []}
        return say("Student added. They can now register", student_id=student_id)

@app.post("/admin/students/{student_id}/details")
def change_student_details(admin_id: AdminID, student_id: str,
                           form: Annotated[ClassInfo, Form()]):
    """Change a student's course, batch and branch (this moves them to another class)."""
    with database() as db:
        student = db["students"].get(student_id)
        if student is None:
            return say("Student not found", ok=False)
        if form.course not in db["courses"]:
            return say("Please choose a course from the list", ok=False)
        branch = clean(form.branch).upper()
        if branch not in db["branches"]:
            return say("Please choose a branch from the list", ok=False)
        student["details"] = (form.course, form.batch_number, branch)   # new tuple
        assigned = db["classes"].get(key_of(student), {})
        note = ""
        if not (assigned.get("lecturer_id") and assigned.get("mentor_id")):
            note = ". This class has no lecturer/mentor assigned yet"
        return say("Student details changed" + note)

@app.delete("/admin/students/{student_id}")
def remove_student(admin_id: AdminID, student_id: str):
    with database() as db:
        student = db["students"].pop(student_id, None)
        if student is None:
            return say("Student ID not found", ok=False)
        db["otps"].pop(f"student:{student['phone']}", None)
        db["sessions"] = {k: v for k, v in db["sessions"].items()
                          if v["user_id"] != student_id}
        return say(f"Student {student_id} removed")

@app.post("/admin/classes")
def assign_class(admin_id: AdminID, form: Annotated[Assignment, Form()]):
    with database() as db:
        if form.course not in db["courses"]:
            return say("Course not found", ok=False)
        for role, staff_id in (("lecturer", form.lecturer_id), ("mentor", form.mentor_id)):
            person = db["staff"].get(staff_id, {})
            if person.get("role") != role:
                return say(f"Choose a valid {role}", ok=False)
            if person.get("branch") != clean(form.branch).upper():
                return say(f"This {role} belongs to a different branch", ok=False)
        key = class_key(form.course, form.batch_number, form.branch)
        db["classes"][key] = {"lecturer_id": form.lecturer_id, "mentor_id": form.mentor_id}
        return say("Lecturer and mentor assigned")

# ---------- Admin: combined classes ----------
@app.post("/admin/combined")
def create_combined(admin_id: AdminID,
                    name: Annotated[str, Form()],
                    courses: Annotated[list[str], Form()],
                    batch_number: Annotated[int, Form(gt=0)],
                    branch: Annotated[str, Form()],
                    lecturer_id: Annotated[str, Form()],
                    mentor_id: Annotated[str, Form()],
                    start_date: Annotated[date, Form()],
                    end_date: Annotated[str, Form()] = ""):
    """Teach 2 or more courses of one batch and branch together, until they are split."""
    name = clean(name)
    courses = list(dict.fromkeys(clean(c) for c in courses))
    branch = clean(branch).upper()
    today = date.today()
    try:
        end = date.fromisoformat(end_date.strip()) if end_date.strip() else None
    except ValueError:
        return say("End date is not valid", ok=False)
    if not name:
        return say("Enter a name for the combined class", ok=False)
    if len(courses) < 2:
        return say("Choose 2 or more different courses", ok=False)
    if start_date > today:
        return say("Start date cannot be in the future", ok=False)
    if end and (end < start_date or end < today):
        return say("End date cannot be before the start date or in the past", ok=False)
    with database() as db:
        if any(c not in db["courses"] for c in courses):
            return say("Course not found", ok=False)
        if branch not in db["branches"]:
            return say("Please choose a branch from the list", ok=False)
        for c in db["combined"].values():
            shared = set(courses) & set(c["courses"])
            if (c["status"] == "Active" and c["batch"] == batch_number
                    and c["branch"] == branch and shared):
                return say(f"{', '.join(sorted(shared))} is already in the active combined "
                           f"class '{c['name']}'. Split it first", ok=False)
        for role, staff_id in (("lecturer", lecturer_id), ("mentor", mentor_id)):
            person = db["staff"].get(staff_id, {})
            if person.get("role") != role:
                return say(f"Choose a valid {role}", ok=False)
            if person.get("branch") != branch:
                return say(f"This {role} belongs to a different branch", ok=False)
        cid = new_id("combined", db["combined"])
        db["combined"][cid] = {"id": cid, "name": name, "courses": courses,
                               "batch": batch_number, "branch": branch,
                               "lecturer_id": lecturer_id, "mentor_id": mentor_id,
                               "start": start_date.isoformat(),
                               "end": end.isoformat() if end else None,
                               "status": "Active", "split_on": None}
        return say(f"Combined class '{name}' created", combined_id=cid)

@app.post("/admin/combined/{combined_id}/split")
def split_combined(admin_id: AdminID, combined_id: str):
    with database() as db:
        c = db["combined"].get(combined_id)
        if c is None:
            return say("Combined class not found", ok=False)
        if c["status"] != "Active":
            return say("This combined class is already split", ok=False)
        c["status"], c["split_on"] = "Split", date.today().isoformat()
        return say(f"'{c['name']}' split. Students are back in their own classes")

# ---------- Admin: bulk add, alumni and group delete ----------
PHONE_OK = re.compile(r"^[6-9][0-9]{9}$")
ALUMNI_EXTRAS = ("completed_on", "lecturer", "mentor", "attendance_percent")

def phone_in_use(db: dict, phone: str) -> bool:
    """Alumni keep their phone number reserved, so a restore always works."""
    return (find_user(db, "student", phone)[0] is not None
            or any(a.get("phone") == phone for a in db["alumni"].values()))

def unique(ids: list) -> list:
    return list(dict.fromkeys(i.strip().upper() for i in ids))

def forget_logins(db: dict, student_id: str, student: dict):
    db["otps"].pop(f"student:{student.get('phone')}", None)
    db["sessions"] = {k: v for k, v in db["sessions"].items() if v["user_id"] != student_id}

def clear_empty_classes(db: dict, keys: set):
    """Drop the lecturer/mentor assignment of classes that no longer have students."""
    used = {key_of(s) for s in db["students"].values()}
    for key in keys - used:
        db["classes"].pop(key, None)

@app.post("/admin/students/bulk")
def add_students_bulk(admin_id: AdminID,
                      course: Annotated[str, Form()],
                      batch_number: Annotated[int, Form(gt=0)],
                      branch: Annotated[str, Form()],
                      csv_text: Annotated[str, Form()]):
    """Add many students at once from CSV text with the columns: name, phone."""
    course, branch = clean(course), clean(branch).upper()
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    columns = {(c or "").strip().lower(): c for c in (reader.fieldnames or [])}
    if "name" not in columns or "phone" not in columns:
        return say("The first row must have the columns: name, phone", ok=False)
    rows = list(reader)
    if not rows:
        return say("No students found in the file", ok=False)
    if len(rows) > 500:
        return say("Please add at most 500 students at a time", ok=False)
    with database() as db:
        if course not in db["courses"]:
            return say("Please choose a course from the list", ok=False)
        if branch not in db["branches"]:
            return say("Please choose a branch from the list", ok=False)
        errors, seen, people = [], {}, []
        for number, row in enumerate(rows, start=2):   # row 1 is the header
            name = clean(row.get(columns["name"]) or "")
            phone = re.sub(r"[\s-]", "", row.get(columns["phone"]) or "")
            if not name:
                errors.append(f"Row {number}: name is missing")
            if not PHONE_OK.match(phone):
                errors.append(f"Row {number}: phone '{phone}' must be 10 digits starting with 6-9")
            elif phone in seen:
                errors.append(f"Row {number}: phone {phone} is repeated (also in row {seen[phone]})")
            elif phone_in_use(db, phone):
                errors.append(f"Row {number}: phone {phone} is already registered")
            else:
                seen[phone] = number
            people.append((name, phone))
        if errors:
            return say(f"Nothing was saved. Fix {len(errors)} problem(s) and try again",
                       ok=False, errors=errors)
        created = []
        for name, phone in people:
            student_id = new_id("student", {**db["students"], **db["alumni"]})
            db["students"][student_id] = {
                "student_user_id": student_id, "registered": True,
                "name": name, "phone": phone,
                "details": (course, batch_number, branch),   # tuple
                "attendance": {}, "Exam": {}, "Quiz": {}, "remarks": []}
            created.append({"Student ID": student_id, "Name": name, "Phone": phone})
        return say(f"{len(created)} students added", students=created)

@app.post("/admin/alumni/move")
def move_to_alumni(admin_id: AdminID,
                   student_ids: Annotated[list[str], Form()],
                   completed_on: Annotated[date, Form()]):
    """Move students to the Alumni table, keeping their full record."""
    ids = unique(student_ids)
    if completed_on > date.today():
        return say("Completion date cannot be in the future", ok=False)
    with database() as db:
        missing = [i for i in ids if i not in db["students"]]
        if missing or not ids:
            return say(f"Student not found: {', '.join(missing) or 'none selected'}. "
                       "Nothing was moved", ok=False)
        keys = {key_of(db["students"][i]) for i in ids}
        for i in ids:
            student = db["students"].pop(i)
            info = profile(db, student)
            db["alumni"][i] = {**student, "completed_on": completed_on.isoformat(),
                               "lecturer": info["lecturer"], "mentor": info["mentor"],
                               "attendance_percent": info["attendance_percent"]}
            forget_logins(db, i, student)
        clear_empty_classes(db, keys)
        return say(f"{len(ids)} student(s) moved to Alumni")

@app.post("/admin/alumni/restore")
def restore_alumni(admin_id: AdminID, student_ids: Annotated[list[str], Form()]):
    ids = unique(student_ids)
    with database() as db:
        missing = [i for i in ids if i not in db["alumni"]]
        if missing or not ids:
            return say(f"Alumni not found: {', '.join(missing) or 'none selected'}. "
                       "Nothing was restored", ok=False)
        for i in ids:
            course, _, branch = db["alumni"][i]["details"]
            if course not in db["courses"]:
                return say(f"Add the course '{course}' back first. Nothing was restored",
                           ok=False)
            if branch not in db["branches"]:
                return say(f"Add the branch '{branch}' back first. Nothing was restored",
                           ok=False)
        for i in ids:
            record = db["alumni"].pop(i)
            for extra in ALUMNI_EXTRAS:
                record.pop(extra, None)
            record["details"] = tuple(record["details"])
            db["students"][i] = record
        return say(f"{len(ids)} student(s) restored")

@app.post("/admin/students/bulk-delete")
def delete_students_bulk(admin_id: AdminID, student_ids: Annotated[list[str], Form()]):
    ids = unique(student_ids)
    with database() as db:
        missing = [i for i in ids if i not in db["students"]]
        if missing or not ids:
            return say(f"Student not found: {', '.join(missing) or 'none selected'}. "
                       "Nothing was deleted", ok=False)
        keys = {key_of(db["students"][i]) for i in ids}
        for i in ids:
            forget_logins(db, i, db["students"].pop(i))
        clear_empty_classes(db, keys)
        return say(f"{len(ids)} student(s) deleted")

@app.post("/admin/alumni/delete")
def delete_alumni(admin_id: AdminID, student_ids: Annotated[list[str], Form()]):
    ids = unique(student_ids)
    with database() as db:
        missing = [i for i in ids if i not in db["alumni"]]
        if missing or not ids:
            return say(f"Alumni not found: {', '.join(missing) or 'none selected'}. "
                       "Nothing was deleted", ok=False)
        for i in ids:
            del db["alumni"][i]
        return say(f"{len(ids)} alumni permanently deleted")

# ---------- Lecturer ----------
@app.get("/lecturer/homepage")
def lecturer_homepage(lecturer_id: LecturerID):
    with database() as db:
        return teaching_page(db, "lecturer", lecturer_id)

@app.post("/lecturer/attendance")
def add_attendance(lecturer_id: LecturerID, form: Annotated[Attendance, Form()]):
    if form.day > date.today():
        return say("You cannot mark a future date", ok=False)
    with database() as db:
        student = own_student(db, "lecturer", lecturer_id, form.student_id)
        day = form.day.isoformat()
        if day in student["attendance"]:
            return say("Already marked for this date. Ask the mentor to correct it", ok=False)
        student["attendance"][day] = form.status.value
        return say("Attendance saved")

# ---------- Mentor ----------
@app.get("/mentor/homepage")
def mentor_homepage(mentor_id: MentorID):
    with database() as db:
        return teaching_page(db, "mentor", mentor_id)

@app.post("/mentor/attendance")
def correct_attendance(mentor_id: MentorID, form: Annotated[Attendance, Form()]):
    with database() as db:
        student = own_student(db, "mentor", mentor_id, form.student_id)
        day = form.day.isoformat()
        if day not in student["attendance"]:
            return say("No attendance recorded on this date", ok=False)
        student["attendance"][day] = form.status.value
        return say("Attendance corrected")

@app.post("/mentor/marks")
def save_marks(mentor_id: MentorID, form: Annotated[Marks, Form()]):
    """Adds new marks, or corrects them if the title already exists."""
    title = clean(form.title)
    with database() as db:
        student = own_student(db, "mentor", mentor_id, form.student_id)
        scores = student[form.category.value]
        action = "corrected" if title in scores else "added"
        scores[title] = form.marks
        return say(f"Marks {action}")

@app.post("/mentor/remarks")
def add_remark(mentor_id: MentorID,
               student_id: Annotated[str, Form()],
               remark: Annotated[str, Form(min_length=1)]):
    with database() as db:
        student = own_student(db, "mentor", mentor_id, student_id)
        student["remarks"].append({"date": date.today().isoformat(),
                                   "by": db["staff"][mentor_id]["name"],
                                   "text": remark.strip()})
        return say("Remark added")

# ---------- Student ----------
@app.get("/student/homepage")
def student_homepage(student_id: StudentID):
    with database() as db:
        return profile(db, db["students"][student_id])