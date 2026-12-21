"""Streamlit front end for the Student Management System (backend: main.py)."""
import csv
import io
from datetime import date

import requests
import streamlit as st

API = "http://127.0.0.1:8000"

st.set_page_config(page_title="Student Management System", page_icon="🎓", layout="wide")


# ---------- API helpers ----------
def api(method, path, **data):
    """Call the backend. Returns the JSON reply, or None after showing an error."""
    token = st.session_state.get("token")
    try:
        r = requests.request(method, API + path, data=data or None,
                             headers={"X-Token": token} if token else {}, timeout=10)
    except requests.RequestException:
        st.error("Cannot reach the server. Start it with: python -m uvicorn main:app --reload")
        return None
    if r.status_code == 401:            # session expired or logged out
        st.session_state.clear()
        st.session_state.flash = "Please login again"
        st.rerun()
    if r.status_code == 422:
        st.error("Please fill all fields correctly (phone: 10 digits starting with 6-9).")
        return None
    if not r.ok:
        try:
            st.error(r.json().get("detail", "Request failed"))
        except ValueError:
            st.error("Server error. Check the uvicorn terminal.")
        return None
    return r.json()


def act(method, path, **data):
    """Do an action: refresh the page if it worked, else show why not."""
    reply = api(method, path, **data)
    if reply is None:
        return
    if reply["ok"]:
        st.session_state.flash = reply["message"]
        st.rerun()
    st.warning(reply["message"])


def who(s):
    return f"{s['name'] or 'Not registered'} ({s['student_user_id']})"


def student_rows(students):
    return [{"Student ID": s["student_user_id"], "Name": s["name"] or "Not registered",
             "Phone": s["phone"], "Course": s["details"]["course"],
             "Batch": s["details"]["batch_number"], "Branch": s["details"]["branch"],
             "Attendance %": s["attendance_percent"]} for s in students]


def show_record(s):
    """Attendance, marks and remarks of one student."""
    percent = s["attendance_percent"]
    st.metric("Attendance", "Not marked" if percent is None else f"{percent}%")
    if s["attendance"]:
        with st.expander("Attendance by date"):
            st.table([{"Date": d, "Status": v} for d, v in sorted(s["attendance"].items())])
    for category in ("Exam", "Quiz"):
        st.subheader(f"{category} marks")
        if s[category]:
            st.table([{"Title": t, "Marks": m} for t, m in s[category].items()])
        else:
            st.caption("No marks yet")
    if "remarks" in s:
        st.subheader("Mentor remarks")
        if not s["remarks"]:
            st.caption("No remarks yet")
        for r in s["remarks"]:
            st.text(f"{r['date']} - {r['by']}: {r['text']}")


def combined_text(s):
    c = s["combined"]
    if not c:
        return "None"
    text = f"{c['name']} ({' + '.join(c['courses'])}), since {c['start']}"
    return text + (f", until {c['end']}" if c["end"] else "")


# ---------- Logged-out screen ----------
def login_screen():
    login_tab, student_tab, admin_tab = st.tabs(
        ["Login", "Register Student", "First Admin Setup"])

    with login_tab:
        role = st.radio("Login as", ["Admin", "Lecturer", "Mentor", "Student"],
                        horizontal=True).lower()
        phone = st.text_input("Phone number", max_chars=10, key="login_phone").strip()
        if st.button("Send OTP") and phone:
            reply = api("POST", f"/{role}/login/request-otp", ph_num=phone)
            if reply:
                (st.info if reply["ok"] else st.warning)(reply["message"])
        otp = st.text_input("Enter OTP", max_chars=6).strip()
        if st.button("Verify and Login", type="primary") and phone and otp:
            reply = api("POST", f"/{role}/login/verify-otp", ph_num=phone, otp=otp)
            if reply and reply["ok"]:
                st.session_state.update(token=reply["token"], role=role,
                                        user_id=reply["user_id"], flash=reply["message"])
                st.rerun()
            elif reply:
                st.warning(reply["message"])
        st.caption("Demo mode: the OTP is printed in the uvicorn terminal.")

    with student_tab:
        st.caption("Get your Student ID, batch and branch from your Admin.")
        with st.form("student_register"):
            student_id = st.text_input("Student ID")
            name = st.text_input("Full name", key="stu_name")
            phone = st.text_input("Phone number", max_chars=10, key="stu_phone")
            batch = st.number_input("Batch number", min_value=1, step=1, key="stu_batch")
            branch = st.selectbox("Branch", (api("GET", "/branches") or {}).get("branches", []),
                                  index=None, placeholder="Select your branch",
                                  key="stu_branch")
            if st.form_submit_button("Register"):
                if not branch:
                    st.warning("Please select your branch")
                else:
                    act("POST", "/student/register", student_id=student_id, full_name=name,
                        ph_num=phone, batch_number=batch, branch=branch)

    with admin_tab:
        st.caption("Only for the first admin. Admins add all other staff after login.")
        with st.form("admin_register"):
            name = st.text_input("Full name", key="adm_name")
            phone = st.text_input("Phone number", max_chars=10, key="adm_phone")
            if st.form_submit_button("Register as Admin"):
                act("POST", "/admin/register", full_name=name, ph_num=phone)


# ---------- Admin ----------
def manage_list(name, items, add_path, delete_path, field):
    """Dropdown of items with an Edit button to add or delete them."""
    plural = name + ("es" if name.endswith("ch") else "s")
    if items:
        st.selectbox(f"Available {plural}", items)
    else:
        st.caption(f"No {plural} yet. Click Edit to add one.")
    flag = f"edit_{plural}"
    editing = st.session_state.get(flag, False)
    if st.button("Done" if editing else "Edit", key=f"toggle_{name}"):
        st.session_state[flag] = not editing
        st.rerun()
    if editing:
        with st.form(f"add_{name}", clear_on_submit=True):
            new = st.text_input(f"New {name} name")
            if st.form_submit_button(f"Add {name}"):
                act("POST", add_path, **{field: new})
        if items:
            gone = st.selectbox(f"{name.title()} to delete", items)
            if st.button(f"Delete {name}"):
                act("POST", delete_path, **{field: gone})


def combined_section(page, staff, staff_label, courses, branches):
    combined = page["combined"]
    if combined:
        st.dataframe([{"Name": c["name"], "Courses": " + ".join(c["courses"]),
                       "Batch": c["batch"], "Branch": c["branch"],
                       "Lecturer": staff_label(c["lecturer_id"]),
                       "Mentor": staff_label(c["mentor_id"]),
                       "Start": c["start"], "End": c["end"] or "-", "Status": c["status"],
                       "Students": str(c["students"]) if c["status"] == "Active" else "-"}
                      for c in combined], hide_index=True)
    else:
        st.caption("No combined classes yet")

    st.subheader("Create a combined class")
    name = st.text_input("Combined name")
    chosen = st.multiselect("Courses to combine", courses)
    batch = st.number_input("Combined batch number", min_value=1, step=1)
    branch = st.selectbox("Combined branch", branches, index=None,
                          placeholder="Select a branch")
    lecturers = [i for i, p in staff.items() if p["role"] == "lecturer" and p["branch"] == branch]
    mentors = [i for i, p in staff.items() if p["role"] == "mentor" and p["branch"] == branch]
    lecturer = st.selectbox("Combined lecturer", lecturers, index=None, format_func=staff_label,
                            placeholder="Choose a branch first" if not branch else "Select")
    mentor = st.selectbox("Combined mentor", mentors, index=None, format_func=staff_label,
                          placeholder="Choose a branch first" if not branch else "Select")
    start = st.date_input("Start date", value=date.today(), max_value=date.today())
    has_end = st.checkbox("Set an end date (it splits by itself after this date)")
    end = st.date_input("End date", value=date.today(), min_value=date.today()) if has_end else None
    if st.button("Create combined class", type="primary"):
        if not (name.strip() and len(chosen) >= 2 and branch and lecturer and mentor):
            st.warning("Enter a name, choose 2 or more courses, a branch, a lecturer and a mentor")
        else:
            act("POST", "/admin/combined", name=name, courses=chosen, batch_number=batch,
                branch=branch, lecturer_id=lecturer, mentor_id=mentor,
                start_date=start.isoformat(), end_date=end.isoformat() if end else "")

    active = {c["id"]: c for c in combined if c["status"] == "Active"}
    if active:
        st.subheader("Split a combined class")
        cid = st.selectbox("Combined class to split", list(active),
                           format_func=lambda i: active[i]["name"])
        sure = st.checkbox("I understand the courses return to their own classes")
        if st.button("Split", disabled=not sure):
            act("POST", f"/admin/combined/{cid}/split")


def to_csv(rows):
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def bulk_section(courses, branches):
    result = st.session_state.get("bulk_result")
    if result:
        st.success(f"{len(result)} students added. Give each student their ID; they log in "
                   "with their phone number and OTP.")
        st.dataframe(result, hide_index=True)
        st.download_button("Download new IDs (CSV)", to_csv(result), "new_students.csv",
                           "text/csv")
        if st.button("Clear this list"):
            st.session_state.pop("bulk_result")
            st.rerun()
        st.divider()
    st.subheader("Add many students from a CSV")
    st.caption("The file needs two columns: name, phone. Everyone in it gets the same "
               "course, batch and branch. If any row has a problem, nothing is saved.")
    course = st.selectbox("Bulk course", courses, index=None,
                          placeholder="Select a course" if courses else "Add a course first")
    batch = st.number_input("Bulk batch number", min_value=1, step=1)
    branch = st.selectbox("Bulk branch", branches, index=None,
                          placeholder="Select a branch" if branches else "Add a branch first")
    uploaded = st.file_uploader("CSV file", type=["csv"])
    pasted = st.text_area("Or paste the rows here", placeholder="name,phone\nAsha,9876543210")
    if st.button("Add all students", type="primary"):
        try:
            text = uploaded.getvalue().decode("utf-8-sig") if uploaded else pasted
        except UnicodeDecodeError:
            st.warning("The file is not a valid CSV text file")
            return
        if not (course and branch and text.strip()):
            st.warning("Select a course and a branch, and add a CSV file or paste rows")
            return
        reply = api("POST", "/admin/students/bulk", course=course, batch_number=batch,
                    branch=branch, csv_text=text)
        if reply is None:
            return
        if reply["ok"]:
            st.session_state.bulk_result = reply["students"]
            st.session_state.flash = reply["message"]
            st.rerun()
        st.warning(reply["message"])
        for error in reply.get("errors", []):
            st.write(f"- {error}")


def alumni_section(page):
    groups = {}
    for s in page["students"]:
        d = s["details"]
        groups.setdefault((d["course"], d["batch_number"], d["branch"]), []).append(s)

    st.subheader("Close a class")
    if not groups:
        st.caption("No active students")
    else:
        gkey = st.selectbox(
            "Class to close", list(groups),
            format_func=lambda k: f"{k[0]} | Batch {k[1]} | {k[2]} ({len(groups[k])} students)")
        members = {s["student_user_id"]: s for s in groups[gkey]}
        ids = list(members)
        chosen = st.multiselect("Students included", ids, default=ids,
                                format_func=lambda i: who(members[i]),
                                key=f"sel_{gkey}_{'-'.join(ids)}")
        done_on = st.date_input("Completion date", value=date.today(), max_value=date.today())
        if st.button("Move to Alumni", type="primary"):
            if chosen:
                act("POST", "/admin/alumni/move", student_ids=chosen,
                    completed_on=done_on.isoformat())
            else:
                st.warning("Select at least one student")
        sure = st.checkbox("I understand deleting students is permanent")
        if st.button("Delete selected students", disabled=not sure):
            if chosen:
                act("POST", "/admin/students/bulk-delete", student_ids=chosen)
            else:
                st.warning("Select at least one student")

    st.divider()
    st.subheader("Alumni")
    alumni = page["alumni"]
    if not alumni:
        st.caption("No alumni yet")
        return
    query = st.text_input("Search alumni").strip().lower()
    found = [a for a in alumni
             if query in " ".join(str(x) for x in [a["student_user_id"], a["name"],
                                                    *a["details"]]).lower()]
    marks = lambda a, c: ", ".join(f"{t}: {m}" for t, m in a[c].items())
    table = [{"Student ID": a["student_user_id"], "Name": a["name"] or "Not registered",
              "Phone": a["phone"] or "-", "Course": a["details"][0],
              "Batch": a["details"][1], "Branch": a["details"][2],
              "Completed": a["completed_on"], "Attendance %": a["attendance_percent"],
              "Lecturer": a["lecturer"] or "-", "Mentor": a["mentor"] or "-",
              "Exam marks": marks(a, "Exam"), "Quiz marks": marks(a, "Quiz")}
             for a in found]
    if not table:
        st.caption("No alumni match your search")
        return
    st.dataframe(table, hide_index=True)
    st.download_button("Download alumni CSV", to_csv(table), "alumni.csv", "text/csv")
    amap = {a["student_user_id"]: a for a in found}
    label = lambda i: f"{amap[i]['name'] or 'Not registered'} ({i})"
    view = st.selectbox("View alumni record", list(amap), format_func=label)
    with st.expander("Attendance, marks and remarks"):
        show_record(amap[view])
    picked = st.multiselect("Alumni selected", list(amap), format_func=label)
    if st.button("Restore selected"):
        if picked:
            act("POST", "/admin/alumni/restore", student_ids=picked)
        else:
            st.warning("Select at least one alumnus")
    sure = st.checkbox("I understand alumni deletion is permanent")
    if st.button("Delete selected alumni", disabled=not sure):
        if picked:
            act("POST", "/admin/alumni/delete", student_ids=picked)
        else:
            st.warning("Select at least one alumnus")


def profile_section(page):
    me = next(p for p in page["staff"] if p["staff_user_id"] == st.session_state.user_id)
    st.write(f"**Admin ID:** {me['staff_user_id']}  \n**Role:** Admin (first admin)  \n"
             f"**Phone:** {me['phone']}")
    st.caption("To hand over, enter the new person's name and phone number below.")
    with st.form("profile_name"):
        name = st.text_input("Profile name", value=me["name"], key=f"pname_{me['name']}")
        if st.form_submit_button("Save name"):
            act("POST", "/admin/profile/name", name=name)
    st.subheader("Change phone number")
    st.caption("An OTP is sent to the new number. The number changes after you enter it, "
               "and other logins of this account are logged out.")
    with st.form("phone_request", clear_on_submit=True):
        new_phone = st.text_input("New phone number", max_chars=10)
        if st.form_submit_button("Send OTP to new number"):
            act("POST", "/admin/profile/phone/request-otp", new_phone=new_phone)
    with st.form("phone_verify", clear_on_submit=True):
        otp = st.text_input("Phone change OTP", max_chars=6)
        if st.form_submit_button("Verify and change phone"):
            act("POST", "/admin/profile/phone/verify", otp=otp)
    st.caption("Demo mode: the OTP is printed in the uvicorn terminal.")


def admin_screen():
    page = api("GET", "/admin/homepage")
    if page is None:
        return
    st.header(page["title"])
    students = {s["student_user_id"]: s for s in page["students"]}
    staff = {p["staff_user_id"]: p for p in page["staff"]}
    courses = page["courses"]
    branches = page["branches"]

    def staff_label(i):
        return f"{staff[i]['name']} ({i})" if i in staff else "Not assigned"

    names = ["Students", "Courses", "Branches", "Staff", "Class Assignment",
             "Combined Classes", "Bulk Add", "Course End & Alumni"]
    if page["is_first"]:
        names.append("Profile")
    tabs = st.tabs(names)
    t_students, t_courses, t_branches, t_staff, t_classes, t_combined, t_bulk, t_alumni = tabs[:8]

    with t_students:
        with st.form("add_student", clear_on_submit=True):
            st.subheader("Add student")
            course = st.selectbox("Course", courses, index=None,
                                  placeholder="Select a course" if courses
                                  else "Add a course first")
            batch = st.number_input("Batch number", min_value=1, step=1, key="new_batch")
            branch = st.selectbox("Branch", branches, index=None,
                                  placeholder="Select a branch" if branches
                                  else "Add a branch first")
            if st.form_submit_button("Add student"):
                if not course or not branch:
                    st.warning("Please select a course and a branch")
                else:
                    act("POST", "/admin/students", course=course, batch_number=batch,
                        branch=branch)
        if students:
            st.subheader("All students")
            st.dataframe(student_rows(students.values()), hide_index=True)
            sid = st.selectbox("Select a student", students,
                               format_func=lambda i: who(students[i]))
            s = students[sid]
            st.caption(f"Student ID: {sid} | Lecturer: {s['lecturer'] or 'Not assigned'} | "
                       f"Mentor: {s['mentor'] or 'Not assigned'} | "
                       f"Combined: {combined_text(s)}")
            with st.expander("View attendance, marks and remarks"):
                percent = s["attendance_percent"]
                st.write(f"Attendance: {'Not marked' if percent is None else percent}")
                st.write({"Dates": s["attendance"], "Exam": s["Exam"], "Quiz": s["Quiz"],
                          "Remarks": s["remarks"]})
            d = s["details"]
            with st.form(f"edit_{sid}"):
                st.write("Change course, batch or branch (this moves the student to "
                         "another class)")
                new_course = st.selectbox(
                    "New course", courses,
                    index=courses.index(d["course"]) if d["course"] in courses else None)
                new_batch = st.number_input("New batch number", min_value=1, step=1,
                                            value=int(d["batch_number"]), key=f"batch_{sid}")
                new_branch = st.selectbox(
                    "New branch", branches,
                    index=branches.index(d["branch"]) if d["branch"] in branches else None)
                if st.form_submit_button("Save changes"):
                    if not new_course or not new_branch:
                        st.warning("Please select a course and a branch")
                    else:
                        act("POST", f"/admin/students/{sid}/details", course=new_course,
                            batch_number=new_batch, branch=new_branch)
            sure = st.checkbox("I understand this permanently deletes the student's data")
            if st.button("Remove student", disabled=not sure):
                act("DELETE", f"/admin/students/{sid}")

    with t_courses:
        manage_list("course", courses, "/admin/courses", "/admin/courses/delete", "course")

    with t_branches:
        manage_list("branch", branches, "/admin/branches", "/admin/branches/delete",
                    "branch")

    with t_staff:
        with st.form("add_staff", clear_on_submit=True):
            st.subheader("Add staff")
            role = st.selectbox("Role", ["Lecturer", "Mentor", "Admin"])
            name = st.text_input("Full name", key="staff_name")
            phone = st.text_input("Phone number", max_chars=10, key="staff_phone")
            branch = st.selectbox("Staff branch", branches, index=None,
                                  placeholder="Select a branch (not needed for Admin)")
            if st.form_submit_button("Add staff"):
                if role != "Admin" and not branch:
                    st.warning("Please select the staff member's branch")
                else:
                    act("POST", "/admin/staff", role=role.lower(), full_name=name,
                        ph_num=phone, branch=branch or "")
        st.dataframe([{"ID": p["staff_user_id"], "Name": p["name"], "Role": p["role"],
                       "Branch": p["branch"] or "-", "Phone": p["phone"]} for p in staff.values()], hide_index=True)
        teachers = [i for i, p in staff.items() if p["role"] != "admin"]
        if teachers:
            st.subheader("Change staff branch")
            who_id = st.selectbox("Staff to change", teachers, format_func=staff_label)
            new_b = st.selectbox("New staff branch", branches, index=None,
                                 placeholder="Select a branch")
            if st.button("Change branch"):
                if new_b:
                    act("POST", f"/admin/staff/{who_id}/branch", branch=new_b)
                else:
                    st.warning("Please select a branch")
        others = [i for i in staff if i != st.session_state.user_id]
        if others:
            gone = st.selectbox("Staff to remove", others, format_func=staff_label)
            if st.button("Remove staff"):
                act("DELETE", f"/admin/staff/{gone}")

    with t_combined:
        combined_section(page, staff, staff_label, courses, branches)

    with t_bulk:
        bulk_section(courses, branches)

    with t_alumni:
        alumni_section(page)

    if page["is_first"]:
        with tabs[8]:
            profile_section(page)

    with t_classes:
        classes = page["classes"]
        if not classes:
            st.caption("Add students first; their classes will appear here.")
            return
        st.dataframe([{"Course": c["course"], "Batch": c["batch_number"],
                       "Branch": c["branch"], "Students": c["students"],
                       "Lecturer": staff_label(c["lecturer_id"]),
                       "Mentor": staff_label(c["mentor_id"]),
                       "Combined now": c["combined"] or "-"} for c in classes],
                     hide_index=True)
        index = st.selectbox(
            "Class", range(len(classes)),
            format_func=lambda i: f"{classes[i]['course']} | Batch "
                                  f"{classes[i]['batch_number']} | {classes[i]['branch']}")
        branch_name = classes[index]["branch"]
        lecturers = [i for i, p in staff.items()
                     if p["role"] == "lecturer" and p["branch"] == branch_name]
        mentors = [i for i, p in staff.items()
                   if p["role"] == "mentor" and p["branch"] == branch_name]
        st.caption(f"Showing lecturers and mentors of branch {branch_name}")
        lecturer = st.selectbox("Lecturer", lecturers, index=None, format_func=staff_label)
        mentor = st.selectbox("Mentor", mentors, index=None, format_func=staff_label)
        if st.button("Assign", type="primary"):
            if lecturer and mentor:
                c = classes[index]
                act("POST", "/admin/classes", course=c["course"],
                    batch_number=c["batch_number"], branch=c["branch"],
                    lecturer_id=lecturer, mentor_id=mentor)
            else:
                st.warning("Select both a lecturer and a mentor")


# ---------- Lecturer and Mentor ----------
def teaching_screen(role):
    """Same homepage for lecturer and mentor; only the entry section differs."""
    page = api("GET", f"/{role}/homepage")
    if page is None:
        return
    st.header(page["title"])
    classes = {c["name"]: c["students"] for c in page["classes"]}
    if not classes:
        st.info("No classes assigned to you yet.")
        return
    name = st.selectbox("Class", classes)
    students = {s["student_user_id"]: s for s in classes[name]}
    if not students:
        st.info("No registered students in this class yet.")
        return
    st.dataframe(student_rows(students.values()), hide_index=True)
    sid = st.selectbox("Student", students, format_func=lambda i: who(students[i]))

    view_col, edit_col = st.columns(2)
    with view_col:
        st.subheader("Student record")
        show_record(students[sid])
    with edit_col:
        if role == "lecturer":
            st.subheader("Mark attendance")
            lecturer_entry(students)
        else:
            st.subheader("Enter and correct")
            mentor_entry(sid, students[sid])


def lecturer_entry(students):
    day = st.date_input("Date", value=date.today(), max_value=date.today())
    with st.form(f"attendance_{day}"):
        chosen = {}
        for sid, s in students.items():
            saved = s["attendance"].get(day.isoformat())
            if saved:
                st.write(f"{who(s)}: **{saved}** (saved)")
            else:
                chosen[sid] = st.radio(who(s), ["Present", "Absent"], index=None,
                                       horizontal=True, key=f"{sid}_{day}")
        st.caption("Once saved, only the mentor can change it.")
        if st.form_submit_button("Save attendance"):
            marked = {sid: v for sid, v in chosen.items() if v}
            if not marked:
                st.warning("Nothing selected")
            else:
                replies = [api("POST", "/lecturer/attendance", student_id=sid,
                               day=day.isoformat(), status=status)
                           for sid, status in marked.items()]
                saved_count = sum(bool(r and r["ok"]) for r in replies)
                st.session_state.flash = f"Attendance saved for {saved_count} student(s)"
                st.rerun()


def mentor_entry(sid, s):
    marks_tab, att_tab, remark_tab = st.tabs(["Marks", "Correct Attendance", "Remarks"])
    with marks_tab:
        with st.form("marks", clear_on_submit=True):
            category = st.selectbox("Category", ["Exam", "Quiz"])
            title = st.text_input("Title")
            value = st.number_input("Marks", 0.0, 100.0)
            st.caption("To correct marks, enter the same title again.")
            if st.form_submit_button("Save marks"):
                act("POST", "/mentor/marks", student_id=sid, category=category,
                    title=title, marks=value)
    with att_tab:
        if s["attendance"]:
            day = st.selectbox("Date", sorted(s["attendance"], reverse=True))
            st.write(f"Current: **{s['attendance'][day]}**")
            status = st.radio("Change to", ["Present", "Absent"], horizontal=True)
            if st.button("Correct attendance"):
                act("POST", "/mentor/attendance", student_id=sid, day=day, status=status)
        else:
            st.caption("No attendance recorded yet")
    with remark_tab:
        with st.form("remark", clear_on_submit=True):
            text = st.text_area("Guidance remark")
            if st.form_submit_button("Add remark"):
                act("POST", "/mentor/remarks", student_id=sid, remark=text)


# ---------- Student ----------
def student_screen():
    s = api("GET", "/student/homepage")
    if s is None:
        return
    d = s["details"]
    st.header(f"Welcome, {s['name']}")
    st.write(f"**Student ID:** {s['student_user_id']}  \n**Course:** {d['course']}  \n"
             f"**Batch:** {d['batch_number']}  \n**Branch:** {d['branch']}  \n"
             f"**Lecturer:** {s['lecturer'] or 'Not assigned'}  \n"
             f"**Mentor:** {s['mentor'] or 'Not assigned'}  \n"
             f"**Combined class:** {combined_text(s)}")
    show_record(s)


# ---------- Main ----------
st.title("🎓 Student Management System")
if "flash" in st.session_state:
    st.success(st.session_state.pop("flash"))

if "token" not in st.session_state:
    login_screen()
else:
    if st.sidebar.button("Logout"):
        if api("POST", "/logout"):
            st.session_state.clear()
            st.session_state.flash = "Logged out successfully"
            st.rerun()
    st.sidebar.caption(f"Logged in: {st.session_state.user_id}")
    role = st.session_state.role
    if role == "admin":
        admin_screen()
    elif role == "student":
        student_screen()
    else:
        teaching_screen(role)