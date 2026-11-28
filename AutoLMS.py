import sys
import os
import json
import requests
from datetime import datetime
from zoneinfo import ZoneInfo
from html.parser import HTMLParser
from PyQt5.QtCore import Qt, QPoint, QThread, pyqtSignal, QTimer
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QLabel, 
    QListWidget, QListWidgetItem, QPushButton, QHBoxLayout,
    QDialog, QLineEdit, QDialogButtonBox
)

if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

CONFIG_PATH = os.path.join(BASE_DIR, "lms_user.json")
COURSES_PATH = os.path.join(BASE_DIR, "lms_courses.json")
ICON_PATH = os.path.join(BASE_DIR, "app_icon.ico")


def load_credentials():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"id": "", "pw": ""}


def save_credentials(user_id, user_pw):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump({"id": user_id.strip(), "pw": user_pw.strip()}, f, ensure_ascii=False, indent=2)


def load_courses():
    if os.path.exists(COURSES_PATH):
        try:
            with open(COURSES_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    return [int(x) for x in data if str(x).isdigit()]
        except Exception:
            pass
    return []


def save_courses(courses_list):
    with open(COURSES_PATH, "w", encoding="utf-8") as f:
        json.dump(courses_list, f, ensure_ascii=False, indent=2)


from datetime import datetime, timedelta

def format_due_date(due_str):
    """UTC 시각에 정확히 9시간을 더해 한국 시각(23:59) 및 D-Day 산출"""
    if not due_str or str(due_str).strip() in ["None", "null", ""]:
        return "마감일 정보 없음"

    try:
        s = str(due_str).strip()
        # '2026-11-10T14:59:00Z' 형태에서 날짜/시간만 추출
        clean_s = s.replace("T", " ").rstrip("Z").split(".")[0]
        
        # UTC 기준 시간 파싱
        dt_utc = datetime.strptime(clean_s[:16], "%Y-%m-%d %H:%M")
        
        # 9시간을 더해 한국 표준시(KST)로 변환 (14:59 -> 23:59)
        dt_kst = dt_utc + timedelta(hours=9)
        now_kst = datetime.now()

        # D-Day 계산
        total_seconds = (dt_kst - now_kst).total_seconds()
        days_diff = (dt_kst.date() - now_kst.date()).days
        hours_left = int(total_seconds // 3600)

        if total_seconds < 0:
            dday_tag = "마감 지남"
        elif days_diff == 0:
            dday_tag = f"오늘 마감 ({max(0, hours_left)}시간 남음)"
        elif days_diff == 1:
            dday_tag = "내일 마감 (D-1)"
        else:
            dday_tag = f"D-{days_diff}"

        return f"~{dt_kst.strftime('%m/%d %H:%M')} [{dday_tag}]"

    except Exception:
        # 혹시 모를 에러 발생 시 원본 출력
        return str(due_str)[:16].replace("T", " ")


class HiddenInputParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.inputs = {}

    def handle_starttag(self, tag, attrs):
        if tag == 'input':
            d = dict(attrs)
            name = d.get('name')
            val = d.get('value', '')
            if name:
                self.inputs[name] = val


class LmsWorker(QThread):
    data_ready = pyqtSignal(dict)
    auth_failed = pyqtSignal()
    status_msg = pyqtSignal(str)

    def __init__(self, user_id, user_pw, course_ids):
        super().__init__()
        self.user_id = user_id
        self.user_pw = user_pw
        self.course_ids = course_ids

    def run(self):
        session = requests.Session()
        session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
            'Accept-Language': 'ko-KR,ko;q=0.9,en-US;q=0.8'
        })

        try:
            self.status_msg.emit("포털 SSO 로그인 진행 중...")
            init_url = (
                "https://kncu.kongju.ac.kr/xn-sso/login.php?auto_login=&sso_only=&cvs_lgn=true&"
                "return_url=https%3A%2F%2Fkncu.kongju.ac.kr%2Fxn-sso%2Fgw-cb.php%3Ffrom%3Dweb_redirect"
                "%26login_type%3Dstandalone%26return_url%3Dhttps%253A%252F%252Fknulms.kongju.ac.kr%252Flearningx%252Flogin"
            )
            init_res = session.get(init_url, timeout=8)

            parser = HiddenInputParser()
            parser.feed(init_res.text)
            payload = parser.inputs
            payload['login_user_id'] = self.user_id
            payload['login_user_password'] = self.user_pw

            real_action_url = (
                "https://kncu.kongju.ac.kr/xn-sso/gw-cb.php?from=web_redirect&login_type=standalone&"
                "return_url=https%3A%2F%2Fknulms.kongju.ac.kr%2Flearningx%2Flogin"
            )
            post_headers = {
                'Origin': 'https://kncu.kongju.ac.kr',
                'Referer': init_url,
                'Content-Type': 'application/x-www-form-urlencoded'
            }

            session.post(real_action_url, data=payload, headers=post_headers, allow_redirects=True, timeout=10)

            token = session.cookies.get('xn_api_token')
            if not token:
                self.auth_failed.emit()
                return

            api_headers = {
                'Accept': 'application/json',
                'Authorization': f'Bearer {token}'
            }

            self.status_msg.emit(f"수강 과목({len(self.course_ids)}개) 분석 중...")
            courses_info = []
            uncompleted_list = []

            for cid in self.course_ids:
                meta_url = f"https://knulms.kongju.ac.kr/learningx/api/v1/courses/{cid}"
                cname = f"과목 ({cid})"
                try:
                    meta_res = session.get(meta_url, headers=api_headers, timeout=5)
                    if meta_res.status_code == 200:
                        m_data = meta_res.json()
                        cname = m_data.get('name') or m_data.get('title') or cname
                except Exception:
                    pass
                
                courses_info.append(cname)

                modules_url = f"https://knulms.kongju.ac.kr/learningx/api/v1/courses/{cid}/modules?include[]=module_items"
                try:
                    mod_res = session.get(modules_url, headers=api_headers, timeout=8)
                    if mod_res.status_code == 200:
                        modules_data = mod_res.json()
                        if isinstance(modules_data, list):
                            for mod in modules_data:
                                for item in mod.get('module_items', []):
                                    cdata = item.get('content_data') or {}
                                    
                                    item_type = str(item.get('type', ''))
                                    content_type = str(item.get('content_type') or cdata.get('content_type', ''))
                                    
                                    # 1. 일반 학습자료(파일 다운로드, 페이지, 과제 등) 배제
                                    if item_type in ['File', 'Attachment', 'Page', 'Discussion', 'Assignment']:
                                        continue
                                    if content_type.lower() in ['pdf', 'ppt', 'pptx', 'doc', 'docx', 'file']:
                                        continue

                                    # 2. 순수 강의 영상 여부 판별
                                    is_video_item = (
                                        content_type in ['attendance_item', 'mp4', 'movie', 'commons', 'video', 'external_tool'] or
                                        cdata.get('use_attendance') is True or
                                        'attendance' in str(item.get('unlock_at_type', '')).lower()
                                    )
                                    
                                    if not is_video_item:
                                        continue

                                    # 3. 출석 완료 여부 판별
                                    att_status = (
                                        item.get('attendance_status') or 
                                        cdata.get('attendance_status') or 
                                        ('attendance' if item.get('completed') is True else 'none')
                                    )

                                    if att_status != 'attendance':
                                        title = cdata.get('title') or item.get('title') or '강의 영상'
                                        raw_due = (
                                            cdata.get('due_at') or 
                                            item.get('due_at') or 
                                            cdata.get('lock_at') or 
                                            item.get('lock_at') or 
                                            cdata.get('close_at') or 
                                            cdata.get('end_at')
                                        )
                                        due_text = format_due_date(raw_due)

                                        uncompleted_list.append({
                                            'course': cname,
                                            'title': title,
                                            'status': '미수강' if att_status == 'none' else att_status,
                                            'due': due_text
                                        })
                except Exception:
                    pass

            self.data_ready.emit({
                "courses": courses_info,
                "uncompleted": uncompleted_list
            })

        except Exception as e:
            self.status_msg.emit(f"통신 에러: {e}")


class CourseManageDialog(QDialog):
    def __init__(self, current_courses, parent=None):
        super().__init__(parent)
        self.setWindowTitle("수강 과목 ID 설정")
        self.resize(420, 210)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        self.setStyleSheet("""
            QDialog { 
                background-color: #FFFFFF; 
            }
            QDialog QLabel {
                color: #000000 !important;
                background-color: transparent;
                font-size: 15px;
                font-weight: 500;
                line-height: 1.4;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
            }
            QDialog QLineEdit {
                color: #000000 !important;
                background-color: #FFFFFF;
                border: 1px solid #767676;
                border-radius: 4px;
                padding: 6px 8px;
                font-size: 15px;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
            }
            QDialog QPushButton {
                color: #000000 !important;
                background-color: #E1E1E1;
                border: 1px solid #ADADAD;
                border-radius: 4px;
                padding: 6px 18px;
                font-size: 14px;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
            }
            QDialog QPushButton:hover { 
                background-color: #E5F1FB; 
                border-color: #0078D7; 
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        layout.addWidget(QLabel("확인할 과목 번호(ID)들을 쉼표(,)로 구분해 입력하세요.\n(예: 50902, 51404)"))

        self.course_field = QLineEdit()
        self.course_field.setText(", ".join(map(str, current_courses)))
        layout.addWidget(self.course_field)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_courses(self):
        text = self.course_field.text()
        tokens = text.replace(" ", "").split(",")
        return [int(t) for t in tokens if t.isdigit()]


class AccountDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("LMS 로그인 계정 등록")
        self.resize(380, 230)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        self.setStyleSheet("""
            QDialog { 
                background-color: #FFFFFF; 
            }
            QDialog QLabel {
                color: #000000 !important;
                background-color: transparent;
                font-size: 15px;
                font-weight: 500;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
            }
            QDialog QLineEdit {
                color: #000000 !important;
                background-color: #FFFFFF;
                border: 1px solid #767676;
                border-radius: 4px;
                padding: 6px 8px;
                font-size: 15px;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
            }
            QDialog QPushButton {
                color: #000000 !important;
                background-color: #E1E1E1;
                border: 1px solid #ADADAD;
                border-radius: 4px;
                padding: 6px 18px;
                font-size: 14px;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
            }
            QDialog QPushButton:hover { 
                background-color: #E5F1FB; 
                border-color: #0078D7; 
            }
        """)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        layout.addWidget(QLabel("공주대학교 포털 학번과 비밀번호를 입력해주세요."))

        self.id_field = QLineEdit()
        self.id_field.setPlaceholderText("학번")
        self.pw_field = QLineEdit()
        self.pw_field.setPlaceholderText("포털 비밀번호")
        self.pw_field.setEchoMode(QLineEdit.Password)

        layout.addWidget(self.id_field)
        layout.addWidget(self.pw_field)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_info(self):
        return self.id_field.text(), self.pw_field.text()


class DesktopFloatingWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.drag_position = None
        self.creds = load_credentials()
        self.course_ids = load_courses()
        self.is_compact = False
        self.last_uncompleted_count = 0

        self.full_width = 330
        self.full_height = 460

        self.init_ui()

        if not self.creds.get("id") or not self.creds.get("pw"):
            QTimer.singleShot(300, self.open_account_dialog)
        elif not self.course_ids:
            QTimer.singleShot(300, self.open_course_dialog)
        else:
            self.start_refresh()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.start_refresh)
        self.timer.start(3600000)

    def init_ui(self):
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.SubWindow)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.resize(self.full_width, self.full_height)

        if os.path.exists(ICON_PATH):
            self.setWindowIcon(QIcon(ICON_PATH))

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(8, 8, 8, 8)

        self.setStyleSheet("""
            QWidget#CardContainer {
                background-color: rgba(22, 27, 34, 0.95);
                border: 1px solid rgba(255, 255, 255, 0.15);
                border-radius: 10px;
            }
            QLabel {
                color: #FFFFFF;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
            }
            QListWidget {
                background: transparent;
                border: none;
                color: #F0F6FC;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
                font-size: 12px;
            }
            QListWidget::item {
                background-color: rgba(255, 255, 255, 0.05);
                border-radius: 6px;
                padding: 8px;
                margin-bottom: 5px;
            }
            QListWidget::item:hover {
                background-color: rgba(255, 255, 255, 0.1);
            }
        """)

        self.container = QWidget(self)
        self.container.setObjectName("CardContainer")
        self.inner_layout = QVBoxLayout(self.container)
        self.inner_layout.setContentsMargins(12, 10, 12, 10)

        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(6)

        self.pin_btn = QPushButton("📌")
        self.pin_btn.setFixedSize(22, 22)
        self.pin_btn.setCursor(Qt.PointingHandCursor)
        self.pin_btn.setStyleSheet("""
            QPushButton { background: transparent; border: none; font-size: 13px; }
            QPushButton:hover { background: rgba(255,255,255,0.15); border-radius: 3px; }
        """)
        self.pin_btn.setToolTip("클릭 시 미니 요약 모드로 축소/확장")
        self.pin_btn.clicked.connect(self.toggle_compact_mode)

        self.header_title = QLabel("LMS 출석 모니터")
        self.header_title.setStyleSheet("font-weight: bold; font-size: 13px; color: #58A6FF;")

        btn_style = """
            QPushButton { 
                background: rgba(255,255,255,0.08); 
                color: #C9D1D9; 
                border-radius: 4px; 
                padding: 3px 7px; 
                font-size: 12px; 
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
            }
            QPushButton:hover { background: rgba(255,255,255,0.18); }
        """

        self.course_btn = QPushButton("과목설정")
        self.course_btn.setCursor(Qt.PointingHandCursor)
        self.course_btn.setStyleSheet(btn_style)
        self.course_btn.clicked.connect(self.open_course_dialog)

        self.account_btn = QPushButton("계정")
        self.account_btn.setCursor(Qt.PointingHandCursor)
        self.account_btn.setStyleSheet(btn_style)
        self.account_btn.clicked.connect(self.open_account_dialog)

        self.refresh_btn = QPushButton("🔄")
        self.refresh_btn.setFixedSize(20, 20)
        self.refresh_btn.setCursor(Qt.PointingHandCursor)
        self.refresh_btn.setStyleSheet("background: transparent; border: none; font-size: 12px;")
        self.refresh_btn.clicked.connect(self.start_refresh)

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(20, 20)
        close_btn.setCursor(Qt.PointingHandCursor)
        close_btn.setStyleSheet("""
            QPushButton { background: transparent; color: #8B949E; border: none; font-size: 12px; }
            QPushButton:hover { color: #F85149; font-weight: bold; }
        """)
        close_btn.clicked.connect(self.safe_exit)

        header_layout.addWidget(self.pin_btn)
        header_layout.addWidget(self.header_title)
        header_layout.addStretch()
        header_layout.addWidget(self.course_btn)
        header_layout.addWidget(self.account_btn)
        header_layout.addWidget(self.refresh_btn)
        header_layout.addWidget(close_btn)
        self.inner_layout.addLayout(header_layout)

        self.list_view = QListWidget()
        self.inner_layout.addWidget(self.list_view)

        self.main_layout.addWidget(self.container)

    def toggle_compact_mode(self):
        self.is_compact = not self.is_compact

        if self.is_compact:
            self.list_view.hide()
            self.course_btn.hide()
            self.account_btn.hide()

            if self.last_uncompleted_count == 0:
                summary_txt = "LMS: 완료 🎉"
            else:
                summary_txt = f"LMS: 미수강 {self.last_uncompleted_count}개 ⚠️"
            self.header_title.setText(summary_txt)

            self.main_layout.setContentsMargins(3, 3, 3, 3)
            self.inner_layout.setContentsMargins(8, 4, 8, 4)
            
            self.resize(240, 1)
            self.adjustSize()
        else:
            self.header_title.setText("LMS 출석 모니터")
            self.course_btn.show()
            self.account_btn.show()
            self.list_view.show()

            self.main_layout.setContentsMargins(8, 8, 8, 8)
            self.inner_layout.setContentsMargins(12, 10, 12, 10)

            self.resize(self.full_width, self.full_height)

    def open_course_dialog(self):
        dlg = CourseManageDialog(self.course_ids, parent=self)
        if dlg.exec_() == QDialog.Accepted:
            new_courses = dlg.get_courses()
            if new_courses:
                self.course_ids = new_courses
                save_courses(self.course_ids)
                self.start_refresh()

    def open_account_dialog(self):
        dlg = AccountDialog(parent=self)
        if dlg.exec_() == QDialog.Accepted:
            uid, upw = dlg.get_info()
            if uid and upw:
                self.creds = {"id": uid, "pw": upw}
                save_credentials(uid, upw)
                if not self.course_ids:
                    self.open_course_dialog()
                else:
                    self.start_refresh()

    def start_refresh(self):
        if not self.creds.get("id") or not self.creds.get("pw"):
            self.open_account_dialog()
            return

        if not self.course_ids:
            self.list_view.clear()
            self.list_view.addItem("ℹ️ [과목설정] 버튼을 눌러 과목 ID를 등록하세요.")
            return

        self.list_view.clear()
        self.list_view.addItem("⏳ 미수강 강의를 확인하는 중...")

        self.worker = LmsWorker(self.creds["id"], self.creds["pw"], self.course_ids)
        self.worker.data_ready.connect(self.render_items)
        self.worker.auth_failed.connect(self.handle_auth_failure)
        self.worker.status_msg.connect(self.update_status)
        self.worker.start()

    def update_status(self, msg):
        self.list_view.clear()
        self.list_view.addItem(f"⏳ {msg}")

    def render_items(self, data):
        self.list_view.clear()
        courses = data.get("courses", [])
        uncompleted = data.get("uncompleted", [])
        self.last_uncompleted_count = len(uncompleted)

        if self.is_compact:
            if self.last_uncompleted_count == 0:
                self.header_title.setText("LMS: 완료 🎉")
            else:
                self.header_title.setText(f"LMS: 미수강 {self.last_uncompleted_count}개 ⚠️")

        if courses:
            courses_str = "\n".join([f"• {c}" for c in courses])
            header_item = QListWidgetItem(f"📚 모니터링 중인 과목 ({len(courses)}개):\n{courses_str}")
            header_item.setForeground(Qt.white)
            self.list_view.addItem(header_item)

        if not uncompleted:
            finish_item = QListWidgetItem("🎉 모든 강의를 수강 완료했습니다!")
            self.list_view.addItem(finish_item)
            return

        for it in uncompleted:
            due_line = f"\n⏰ 마감: {it['due']}" if it.get('due') else ""
            text = f"[{it['course']}]\n▶ {it['title']}\n상태: {it['status']}{due_line}"
            item = QListWidgetItem(text)
            self.list_view.addItem(item)

    def handle_auth_failure(self):
        self.list_view.clear()
        self.list_view.addItem("⚠️ 로그인 실패: 학번/비밀번호를 확인하세요.\n상단 [계정] 버튼을 눌러 다시 입력하세요.")

    def safe_exit(self):
        self.close()
        os._exit(0)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.drag_position = event.globalPos()

    def mouseMoveEvent(self, event):
        if self.drag_position is not None:
            delta = QPoint(event.globalPos() - self.drag_position)
            self.move(self.x() + delta.x(), self.y() + delta.y())
            self.drag_position = event.globalPos()

    def mouseReleaseEvent(self, event):
        self.drag_position = None


if __name__ == '__main__':
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)

    app = QApplication(sys.argv)
    if os.path.exists(ICON_PATH):
        app.setWindowIcon(QIcon(ICON_PATH))

    widget = DesktopFloatingWidget()
    widget.show()
    sys.exit(app.exec_())
