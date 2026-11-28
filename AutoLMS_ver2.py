import sys
import os
import json
import math
import requests
from datetime import datetime, timedelta
from html.parser import HTMLParser
from PyQt5.QtCore import Qt, QPoint, QThread, pyqtSignal, QTimer, QSize, QRect
from PyQt5.QtGui import QIcon, QFontMetrics
from PyQt5.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QPushButton, QHBoxLayout,
    QDialog, QLineEdit, QDialogButtonBox, QCheckBox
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


def format_due_date(due_str):
    if not due_str or str(due_str).strip() in ["None", "null", ""]:
        return "마감일 정보 없음"

    try:
        s = str(due_str).strip()
        clean_s = s.replace("T", " ").rstrip("Z").split(".")[0]
        dt_utc = datetime.strptime(clean_s[:16], "%Y-%m-%d %H:%M")
        dt_kst = dt_utc + timedelta(hours=9)
        now_kst = datetime.now()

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


def create_xn_sso_session(user_id, user_pw):
    """오직 공주대 포털 xn-sso 경로로만 로그인해 xn_api_token 발급"""
    session = requests.Session()
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/127.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'ko-KR,ko;q=0.9,en-US;q=0.8'
    })

    init_url = (
        "https://kncu.kongju.ac.kr/xn-sso/login.php?auto_login=&sso_only=&cvs_lgn=true&"
        "return_url=https%3A%2F%2Fkncu.kongju.ac.kr%2Fxn-sso%2Fgw-cb.php%3Ffrom%3Dweb_redirect"
        "%26login_type%3Dstandalone%26return_url%3Dhttps%253A%252F%252Fknulms.kongju.ac.kr%252Flearningx%252Flogin"
    )
    init_res = session.get(init_url, timeout=8)

    parser = HiddenInputParser()
    parser.feed(init_res.text)
    payload = parser.inputs
    payload['login_user_id'] = user_id
    payload['login_user_password'] = user_pw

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
    return session, token


def extract_courses_from_json(node, found_map):
    if isinstance(node, list):
        for item in node:
            extract_courses_from_json(item, found_map)
    elif isinstance(node, dict):
        for k in ['course_id', 'canvas_course_id', 'id']:
            val = node.get(k)
            if val is not None and str(val).isdigit():
                cid_int = int(val)
                if k == 'id' and cid_int < 1000:
                    continue
                cname = (
                    node.get('course_name') or
                    node.get('course_title') or
                    node.get('name') or
                    node.get('title')
                )
                if cid_int not in found_map or (cname and not found_map[cid_int]):
                    found_map[cid_int] = str(cname).strip() if cname else ""

        for v in node.values():
            if isinstance(v, (dict, list)):
                extract_courses_from_json(v, found_map)


class CourseFetchWorker(QThread):
    courses_ready = pyqtSignal(list)
    fetch_failed = pyqtSignal(str)

    def __init__(self, user_id, user_pw):
        super().__init__()
        self.user_id = user_id
        self.user_pw = user_pw

    def run(self):
        try:
            session, token = create_xn_sso_session(self.user_id, self.user_pw)
            if not token:
                self.fetch_failed.emit("로그인 실패: 학번과 비밀번호를 먼저 확인하세요.")
                return

            api_headers = {
                'Accept': 'application/json',
                'Authorization': f'Bearer {token}',
                'Referer': 'https://knulms.kongju.ac.kr/learningx/dashboard'
            }

            term_ids = ["35"]
            try:
                t_res = session.get(
                    "https://knulms.kongju.ac.kr/learningx/api/v1/terms",
                    headers=api_headers,
                    timeout=5
                )
                if t_res.status_code == 200:
                    t_data = t_res.json()
                    t_list = t_data if isinstance(t_data, list) else t_data.get('enrollment_terms', [])
                    valid_ids = [
                        str(t['id']) for t in t_list
                        if isinstance(t, dict) and str(t.get('id', '')).isdigit()
                    ]
                    if valid_ids:
                        latest_id = sorted(valid_ids, key=int, reverse=True)[0]
                        if latest_id not in term_ids:
                            term_ids.insert(0, latest_id)
            except Exception:
                pass

            found_map = {}
            for tid in term_ids:
                url = f"https://knulms.kongju.ac.kr/learningx/api/v1/learn_activities/learnstatus?term_ids={tid}&type=subsection"
                try:
                    res = session.get(url, headers=api_headers, timeout=8)
                    if res.status_code == 200:
                        extract_courses_from_json(res.json(), found_map)
                        if found_map:
                            break
                except Exception:
                    continue

            if not found_map:
                self.fetch_failed.emit("과목 목록을 가져오지 못했습니다. 아래 칸에 직접 ID를 입력해 주세요.")
                return

            result_list = []
            for cid in sorted(found_map.keys()):
                meta_url = f"https://knulms.kongju.ac.kr/learningx/api/v1/courses/{cid}"
                try:
                    m_res = session.get(meta_url, headers=api_headers, timeout=5)
                    if m_res.status_code == 200:
                        m_data = m_res.json()
                        cname = m_data.get('name') or m_data.get('title')
                        if cname:
                            result_list.append({"id": cid, "name": str(cname).strip()})
                except Exception:
                    continue

            if not result_list:
                self.fetch_failed.emit("유효한 수강 과목을 찾지 못했습니다.")
                return

            self.courses_ready.emit(result_list)

        except Exception as e:
            self.fetch_failed.emit(f"목록 조회 중 오류: {e}")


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
        try:
            self.status_msg.emit("포털 SSO 로그인 진행 중...")
            session, token = create_xn_sso_session(self.user_id, self.user_pw)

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

                                    if item_type in ['File', 'Attachment', 'Page', 'Discussion', 'Assignment']:
                                        continue
                                    if content_type.lower() in ['pdf', 'ppt', 'pptx', 'doc', 'docx', 'file']:
                                        continue

                                    is_video_item = (
                                        content_type in ['attendance_item', 'mp4', 'movie', 'commons', 'video', 'external_tool'] or
                                        cdata.get('use_attendance') is True or
                                        'attendance' in str(item.get('unlock_at_type', '')).lower()
                                    )

                                    if not is_video_item:
                                        continue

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
    def __init__(self, creds, current_courses, parent=None):
        super().__init__(parent)
        self.creds = creds
        self.current_courses = set(current_courses)
        self.fetch_worker = None
        self.checkbox_map = {}

        self.setWindowTitle("수강 과목 선택")
        self.resize(440, 470)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        self.setStyleSheet("""
            QDialog { background-color: #FFFFFF; }
            QDialog QLabel {
                color: #000000;
                font-size: 14px;
                font-weight: 500;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
            }
            QDialog QListWidget {
                color: #000000;
                background-color: #F9F9F9;
                border: 1px solid #CCCCCC;
                border-radius: 4px;
                padding: 4px;
                outline: none;
            }
            QDialog QListWidget::item {
                background: transparent;
                border: none;
                padding: 0px;
                margin: 0px;
            }
            QDialog QLineEdit {
                color: #000000;
                background-color: #FFFFFF;
                border: 1px solid #767676;
                border-radius: 4px;
                padding: 6px 8px;
                font-size: 13px;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
            }
            QDialog QPushButton {
                color: #000000;
                background-color: #E1E1E1;
                border: 1px solid #ADADAD;
                border-radius: 4px;
                padding: 5px 12px;
                font-size: 13px;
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

        top_bar = QHBoxLayout()
        self.status_label = QLabel("LearningX에서 수강 과목 조회 중...")
        self.reload_btn = QPushButton("다시 불러오기")
        self.reload_btn.clicked.connect(self.start_fetch)
        top_bar.addWidget(self.status_label)
        top_bar.addStretch()
        top_bar.addWidget(self.reload_btn)
        layout.addLayout(top_bar)

        select_bar = QHBoxLayout()
        select_bar.setSpacing(6)
        self.select_all_btn = QPushButton("전체 선택")
        self.deselect_all_btn = QPushButton("전체 해제")
        self.select_all_btn.clicked.connect(lambda: self.set_all_checked(True))
        self.deselect_all_btn.clicked.connect(lambda: self.set_all_checked(False))
        select_bar.addWidget(self.select_all_btn)
        select_bar.addWidget(self.deselect_all_btn)
        select_bar.addStretch()
        layout.addLayout(select_bar)

        self.course_list_widget = QListWidget()
        self.course_list_widget.setMinimumHeight(200)
        self.course_list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.course_list_widget.setSelectionMode(QListWidget.NoSelection)
        self.course_list_widget.setFocusPolicy(Qt.NoFocus)
        layout.addWidget(self.course_list_widget, stretch=1)

        manual_label = QLabel("목록에 없는 과목 ID 수동 추가 (쉼표 구분, 선택사항):")
        manual_label.setMinimumHeight(22)
        layout.addWidget(manual_label)

        self.manual_field = QLineEdit()
        self.manual_field.setPlaceholderText("예: 50902, 51404")
        layout.addWidget(self.manual_field)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.start_fetch()

    def set_all_checked(self, checked):
        for cb in self.checkbox_map.values():
            cb.setChecked(checked)

    def add_wrapped_course_row(self, cid, cname, is_checked):
        from PyQt5.QtGui import QFont

        row_widget = QWidget()
        row_widget.setObjectName("CourseRow")
        row_widget.setStyleSheet("""
            QWidget#CourseRow {
                background: transparent;
                border-bottom: 1px solid #EAEAEA;
            }
            QWidget#CourseRow:hover {
                background-color: #E5F1FB;
            }
        """)

        row_layout = QHBoxLayout(row_widget)
        row_layout.setContentsMargins(10, 8, 10, 8)
        row_layout.setSpacing(10)

        cb = QCheckBox()
        cb.setFixedSize(18, 18)
        cb.setChecked(is_checked)
        cb.setCursor(Qt.PointingHandCursor)

        full_text = f"{cname} (ID: {cid})"
        label = QLabel(full_text)
        label.setWordWrap(True)
        label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        label.setCursor(Qt.PointingHandCursor)

        font = QFont("Malgun Gothic", 10)
        label.setFont(font)
        label.setStyleSheet("QLabel { color: #000000; background: transparent; }")
        label.mousePressEvent = lambda event, checkbox=cb: checkbox.toggle()

        # 실제 뷰포트 너비에서 좌우 여백(20) + 체크박스(18) + 간격(10) + 스크롤바 여유(16)를 뺀 실제 폭 적용
        vp_width = self.course_list_widget.viewport().width()
        if vp_width <= 50:
            vp_width = 390
        real_label_width = max(200, vp_width - 64)
        label.setFixedWidth(real_label_width)

        row_layout.addWidget(cb, alignment=Qt.AlignVCenter)
        row_layout.addWidget(label, stretch=1)

        # Qt 레이아웃 엔진이 직접 계산한 실제 크기를 그대로 item에 반영
        row_widget.adjustSize()
        item = QListWidgetItem()
        item.setSizeHint(row_widget.sizeHint())

        self.course_list_widget.addItem(item)
        self.course_list_widget.setItemWidget(item, row_widget)
        self.checkbox_map[cid] = cb

    def start_fetch(self):
        if not self.creds.get("id") or not self.creds.get("pw"):
            self.status_label.setText("⚠️ 계정이 등록되지 않았습니다.")
            return

        self.reload_btn.setEnabled(False)
        self.select_all_btn.setEnabled(False)
        self.deselect_all_btn.setEnabled(False)
        self.course_list_widget.clear()
        self.checkbox_map.clear()
        self.status_label.setText("⏳ LearningX에서 과목 목록 조회 중...")

        self.fetch_worker = CourseFetchWorker(self.creds["id"], self.creds["pw"])
        self.fetch_worker.courses_ready.connect(self.populate_courses)
        self.fetch_worker.fetch_failed.connect(self.handle_fetch_error)
        self.fetch_worker.finished.connect(self.on_fetch_finished)
        self.fetch_worker.start()

    def on_fetch_finished(self):
        self.reload_btn.setEnabled(True)
        self.select_all_btn.setEnabled(True)
        self.deselect_all_btn.setEnabled(True)

    def populate_courses(self, courses):
        self.course_list_widget.clear()
        self.checkbox_map.clear()
        self.status_label.setText(f"모니터링할 과목을 체크하세요 (총 {len(courses)}개 발견):")

        fetched_ids = set()
        for c in courses:
            cid = c["id"]
            cname = c["name"]
            fetched_ids.add(cid)
            self.add_wrapped_course_row(cid, cname, cid in self.current_courses)

        extra_ids = [str(cid) for cid in self.current_courses if cid not in fetched_ids]
        if extra_ids:
            self.manual_field.setText(", ".join(extra_ids))

    def handle_fetch_error(self, err_msg):
        self.status_label.setText(f"⚠️ {err_msg}")
        if self.current_courses:
            self.manual_field.setText(", ".join(map(str, self.current_courses)))

    def get_courses(self):
        selected = [cid for cid, cb in self.checkbox_map.items() if cb.isChecked()]

        manual_text = self.manual_field.text()
        for token in manual_text.replace(" ", "").split(","):
            if token.isdigit():
                cid = int(token)
                if cid not in selected:
                    selected.append(cid)

        return selected


class AccountDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("LMS 로그인 계정 등록")
        self.resize(380, 230)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        self.setStyleSheet("""
            QDialog { background-color: #FFFFFF; }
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
                outline: none;
            }
            QListWidget::item {
                background: transparent;
                border: none;
                padding: 0px;
                margin-bottom: 5px;
            }
            QScrollBar:vertical {
                background: transparent;
                width: 6px;
                margin: 2px 0px 2px 2px;
            }
            QScrollBar::handle:vertical {
                background: rgba(255, 255, 255, 0.2);
                min-height: 24px;
                border-radius: 3px;
            }
            QScrollBar::handle:vertical:hover {
                background: rgba(88, 166, 255, 0.55);
            }
            QScrollBar::add-line:vertical,
            QScrollBar::sub-line:vertical {
                height: 0px;
                background: none;
            }
            QScrollBar::add-page:vertical,
            QScrollBar::sub-page:vertical {
                background: none;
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
        self.list_view.setWordWrap(True)
        self.list_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.list_view.setSelectionMode(QListWidget.NoSelection)
        self.list_view.setFocusPolicy(Qt.NoFocus)
        self.inner_layout.addWidget(self.list_view)

        self.main_layout.addWidget(self.container)

    def add_wrapped_item(self, text, text_color="#F0F6FC", bg_color="rgba(255, 255, 255, 0.05)"):
        """띄어쓰기 없는 긴 문자열도 카드 너비에 맞춰 강제 줄바꿈하는 아이템 추가"""
        item = QListWidgetItem()
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet(f"""
            QLabel {{
                color: {text_color};
                background-color: {bg_color};
                border-radius: 6px;
                padding: 8px;
                font-family: 'Segoe UI', 'Malgun Gothic', sans-serif;
                font-size: 12px;
            }}
        """)

        avail_width = max(200, self.full_width - 48)
        label.setFixedWidth(avail_width)
        label.adjustSize()

        item.setSizeHint(label.sizeHint())
        self.list_view.addItem(item)
        self.list_view.setItemWidget(item, label)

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
        if not self.creds.get("id") or not self.creds.get("pw"):
            self.open_account_dialog()
            return

        dlg = CourseManageDialog(self.creds, self.course_ids, parent=self)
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
            self.add_wrapped_item("ℹ️ [과목설정] 버튼을 눌러 과목을 선택하세요.")
            return

        self.list_view.clear()
        self.add_wrapped_item("⏳ 미수강 강의를 확인하는 중...")

        self.worker = LmsWorker(self.creds["id"], self.creds["pw"], self.course_ids)
        self.worker.data_ready.connect(self.render_items)
        self.worker.auth_failed.connect(self.handle_auth_failure)
        self.worker.status_msg.connect(self.update_status)
        self.worker.start()

    def update_status(self, msg):
        self.list_view.clear()
        self.add_wrapped_item(f"⏳ {msg}")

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
            self.add_wrapped_item(
                f"📚 모니터링 중인 과목 ({len(courses)}개):\n{courses_str}",
                text_color="#FFFFFF"
            )

        if not uncompleted:
            self.add_wrapped_item("🎉 모든 강의를 수강 완료했습니다!")
            return

        for it in uncompleted:
            due_line = f"\n⏰ 마감: {it['due']}" if it.get('due') else ""
            text = f"[{it['course']}]\n▶ {it['title']}\n상태: {it['status']}{due_line}"
            self.add_wrapped_item(text)

    def handle_auth_failure(self):
        self.list_view.clear()
        self.add_wrapped_item("⚠️ 로그인 실패: 학번/비밀번호를 확인하세요.\n상단 [계정] 버튼을 눌러 다시 입력하세요.")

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
