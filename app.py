"""
📊 My Invest Desk — 진입점(라우터). 실제 화면은 views/ 폴더에 있음.
  - views/dashboard.py : 대시보드
  - views/news.py      : 뉴스 센터
  - views/track.py     : AI 판정 성과
  - views/alerts.py    : 알림 (텔레그램/디스코드)
  - views/stocks.py    : 종목 관리
"""
# 실행: (프로젝트 폴더에서) streamlit run app.py  →  http://localhost:8501

import streamlit as st

from common import PAGES, page

st.set_page_config(page_title="My Invest Desk", page_icon="📊", layout="wide")

# 페이지를 파일 경로 문자열이 아닌 st.Page 객체로 연결
# (Windows에서 드라이브 문자 대소문자(c:/C:) 차이로 page_link가 실패하는 문제 회피)
st.navigation([page(k) for k in PAGES], position="hidden").run()
