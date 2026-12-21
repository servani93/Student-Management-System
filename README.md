# Student Management System

Role-based Student Management System built with **FastAPI** and **Streamlit**, to ease student management for institutes.

## Features
- Four roles: **Admin, Lecturer, Mentor, Student**
- Phone number + **OTP login** with session tokens (1-hour expiry)
- Admin manages courses, branches, staff and students (single add or **CSV bulk add**)
- Admin assigns a lecturer and mentor to each class (course + batch + branch)
- **Combined classes**: teach 2 or more courses together, then split on an end date
- Lecturer marks attendance; mentor corrects it and adds exam/quiz marks and remarks
- Students see their own attendance %, marks and remarks
- **Alumni**: move finished classes to Alumni, restore or delete later
- Input validation with Pydantic and Enum (phone, marks 0-100, Exam/Quiz, Present/Absent)

## Tech Stack
Python · FastAPI · Pydantic · Streamlit · JSON file storage

## Project Structure
```
main.py              # FastAPI backend (API, validation, access control)
app.py               # Streamlit front end
requirements.txt     # Dependencies
sms_institute.json   # Demo data (dummy)
```

## Getting Started
1. Clone the repo and create a virtual environment:
   ```
   python -m venv venv
   venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. Start the backend (terminal 1):
   ```
   python -m uvicorn main:app --reload
   ```
3. Start the UI (terminal 2):
   ```
   streamlit run app.py
   ```
4. Open the Streamlit URL shown in the terminal.

## Demo Login
The data in `sms_institute.json` is dummy.
OTPs are **printed in the uvicorn terminal** (demo mode, no SMS provider yet).

| Role | Phone |
|------|-------|
| Admin | `<phone>` |
| Lecturer | `<phone>` |
| Mentor | `<phone>` |
| Student | `<phone>` |

To start fresh, delete `sms_institute.json` and use the **First Admin Setup** tab.

## Roadmap
- Real SMS provider for OTP
- SQLite/PostgreSQL database instead of the JSON file
- Parent login, performance analytics, daily tasks and quizzes
- Deployment for coaching institutes

## Author
Sevya Sri Servani · [LinkedIn](https://www.linkedin.com/in/sevya-sri-servani-vajrala-449aa99a) · [GitHub](https://github.com/servani93)
