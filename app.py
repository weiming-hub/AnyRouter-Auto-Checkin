#!/usr/bin/env python3

import os
import sys
import time
import html
import requests
from datetime import datetime
from playwright.sync_api import sync_playwright

# 凭据只从环境变量或 GitHub Secrets 读取；绝不写入日志。
USER_ID = (os.getenv("USER_ID") or "").strip()
API_TOKEN = (os.getenv("API_TOKEN") or "").strip()
TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN") or ""
TG_CHAT_ID = os.getenv("TG_CHAT_ID") or ""

SITE_URL = "https://anyrouter.top"
QUOTA_PER_DOLLAR = 500000
WAF_COOKIE_NAMES = ["acw_tc", "cdn_sec_tc", "acw_sc__v2"]


def log(level: str, msg: str):
    """带时间戳的日志输出。调用方不得传入凭据或原始响应。"""
    ts = datetime.now().strftime("%H:%M:%S")
    print(f"[{ts}] [{level}] {msg}", flush=True)


def send_telegram(message: str) -> bool:
    """发送 Telegram 消息（保持原有可选通知行为）。"""
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        log("WARN", "Telegram 配置不完整，跳过发送")
        print(f"--- 消息内容 ---\n{message}\n---------------")
        return False

    try:
        url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
        data = {"chat_id": TG_CHAT_ID, "text": message, "parse_mode": "HTML"}
        resp = requests.post(url, json=data, timeout=30)
        resp.raise_for_status()
        log("INFO", "Telegram 消息发送成功")
        return True
    except requests.RequestException as exc:
        # 异常可能包含 URL 或敏感信息，只记录类型。
        log("ERROR", f"Telegram 发送失败: {type(exc).__name__}")
        return False


def get_waf_cookies() -> dict:
    """访问登录页以获取 WAF Cookie；不登录，也不读取站点账户数据。"""
    log("INFO", f"使用浏览器获取 WAF Cookie（访问 {SITE_URL}/login）...")
    waf_cookies = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-setuid-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
        )
        try:
            context = browser.new_context(
                viewport={"width": 1280, "height": 720},
                user_agent=(
                    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
                ),
            )
            page = context.new_page()
            try:
                page.goto(f"{SITE_URL}/login", wait_until="domcontentloaded", timeout=30000)
            except Exception as exc:
                log("WARN", f"访问登录页面失败（{type(exc).__name__}）")
            page.wait_for_timeout(3000)
            for cookie in context.cookies():
                name, value = cookie.get("name"), cookie.get("value")
                if name in WAF_COOKIE_NAMES and value:
                    waf_cookies[name] = value
        finally:
            browser.close()

    if waf_cookies:
        log("INFO", f"获取到 {len(waf_cookies)} 个 WAF Cookie: {list(waf_cookies.keys())}")
    else:
        log("WARN", "未获取到 WAF Cookie")
    return waf_cookies


def build_headers() -> dict:
    """为 AnyRouter API 请求设置 Bearer Token。"""
    return {
        "Authorization": f"Bearer {API_TOKEN}",
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/138.0.0.0 Safari/537.36"
        ),
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Referer": SITE_URL,
        "Origin": SITE_URL,
        "Connection": "keep-alive",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "new-api-user": USER_ID,
    }


class CheckinError(Exception):
    """不包含凭据、可安全写入日志和通知的错误。"""


def get_user_info(session: requests.Session, headers: dict) -> dict:
    """通过 Bearer Token 读取用户信息并验证响应格式。"""
    url = f"{SITE_URL}/api/user/self"
    try:
        resp = session.get(url, headers=headers, timeout=30)
    except requests.RequestException as exc:
        raise CheckinError(f"用户信息请求失败（{type(exc).__name__}），请检查网络或服务状态") from exc

    if resp.status_code == 401:
        raise CheckinError("用户信息接口 HTTP 401：Bearer Token 认证被拒绝")
    if resp.status_code == 403:
        raise CheckinError("用户信息接口 HTTP 403：访问被拒绝，可能是防护拦截或权限问题")
    if resp.status_code != 200:
        raise CheckinError(f"用户信息接口 HTTP {resp.status_code}，请检查站点状态")
    try:
        data = resp.json()
    except (ValueError, requests.exceptions.JSONDecodeError) as exc:
        raise CheckinError("用户信息接口未返回 JSON，可能被防护页面拦截或接口已变化") from exc
    if not isinstance(data, dict) or data.get("success") is not True or not isinstance(data.get("data"), dict):
        raise CheckinError("用户信息接口未确认认证成功，请检查 API_TOKEN 及接口响应格式")
    user_data = data["data"]
    return {
        "quota": user_data.get("quota"),
        "used_quota": user_data.get("used_quota"),
        "username": user_data.get("username", ""),
        "id": user_data.get("id", 0),
    }


def do_check_in(session: requests.Session, headers: dict) -> bool:
    """只发起一次签到 POST；失败或结果不明时绝不自动重试。"""
    url = f"{SITE_URL}/api/user/checkin"
    checkin_headers = {**headers, "Content-Type": "application/json", "X-Requested-With": "XMLHttpRequest"}
    try:
        resp = session.post(url, headers=checkin_headers, timeout=30)
    except requests.RequestException as exc:
        raise CheckinError(
            f"签到请求失败（{type(exc).__name__}）；结果未知，请先在站点核对，勿重试"
        ) from exc

    log("INFO", f"签到接口响应: HTTP {resp.status_code}")
    if resp.status_code in (401, 403):
        if resp.status_code == 403:
            raise CheckinError("签到接口 HTTP 403：访问被拒绝，可能需要 Turnstile 等交互验证；未绕过、未重试")
        raise CheckinError("签到接口 HTTP 401：认证被拒绝；未重试")
    if resp.status_code != 200:
        raise CheckinError(f"签到接口 HTTP {resp.status_code}：未确认成功，请先在站点核对，勿重试")
    try:
        result = resp.json()
    except (ValueError, requests.exceptions.JSONDecodeError) as exc:
        raise CheckinError("签到接口未返回 JSON，结果未确认；请先在站点核对，勿重试") from exc
    if not isinstance(result, dict):
        raise CheckinError("签到接口响应格式异常，结果未确认；请先在站点核对，勿重试")
    error_msg = str(result.get("msg") or result.get("message") or "")
    already_keywords = ("已经签到", "已签到", "重复签到", "already checked", "already signed")
    if any(keyword in error_msg.lower() for keyword in already_keywords):
        log("INFO", "今日已签到过")
        return True
    if result.get("success") is False:
        verification_keywords = ("turnstile", "captcha", "人机验证", "人机校验", "请先验证", "验证失败")
        if any(keyword in error_msg.lower() for keyword in verification_keywords):
            raise CheckinError("签到接口要求 Turnstile/交互验证；未绕过、未重试，请先在站点完成正常验证")
        raise CheckinError("签到接口返回失败；未重试")
    if result.get("success") is True or (type(result.get("ret")) is int and result["ret"] == 1) or (type(result.get("code")) is int and result["code"] == 0):
        log("INFO", "签到成功")
        return True
    raise CheckinError("签到接口未报告成功，结果未确认；请先在站点核对，勿重试")


def format_balance(quota: int) -> str:
    """将 quota 转换为美元显示。"""
    if quota is None:
        return "N/A"
    balance = quota / QUOTA_PER_DOLLAR
    if balance == int(balance):
        return f"{int(balance)}$"
    return f"{balance:.2f}$"


def run_checkin():
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    log("INFO", "=" * 50)
    log("INFO", "Anyrouter 领币脚本启动")
    log("INFO", f"时间: {now_str}")
    log("INFO", f"用户 ID: {USER_ID}")
    log("INFO", "=" * 50)

    missing = [name for name, value in (("USER_ID", USER_ID), ("API_TOKEN", API_TOKEN)) if not value]
    if missing:
        raise CheckinError("必填配置缺失：" + ", ".join(missing))

    waf_cookies = get_waf_cookies()
    session = requests.Session()
    for name, value in waf_cookies.items():
        session.cookies.set(name, value, domain="anyrouter.top", path="/")
    log("INFO", f"已设置 {len(waf_cookies)} 个 WAF Cookie")

    headers = build_headers()
    log("INFO", "通过 Bearer Token 验证用户信息...")
    user_info_1 = get_user_info(session, headers)
    if str(user_info_1.get("id", "")) != USER_ID:
        raise CheckinError("Bearer Token 所属用户与 USER_ID 不匹配；已中止签到")

    log("INFO", "登录验证成功，用户 ID 匹配")
    first_balance = format_balance(user_info_1.get("quota", 0))
    log("INFO", f"初始余额: {first_balance}")
    log("INFO", f"API Quota: {user_info_1.get('quota')}, Used: {user_info_1.get('used_quota')}")

    # 单次真实签到：此处只调用一次 POST；任何失败均不重试。
    log("INFO", "执行一次签到请求...")
    do_check_in(session, headers)

    time.sleep(3)
    try:
        user_info_2 = get_user_info(session, headers)
        if str(user_info_2.get("id", "")) != USER_ID:
            raise CheckinError("签到后读取到的用户 ID 不匹配")
    except CheckinError as exc:
        log("WARN", f"签到后余额刷新失败: {exc}")
        user_info_2 = None

    second_balance = format_balance(user_info_2.get("quota")) if user_info_2 else "N/A"
    log("INFO", f"刷新后余额: {second_balance}")
    if user_info_2:
        log("INFO", f"API Quota: {user_info_2.get('quota')}, Used: {user_info_2.get('used_quota')}")

    if user_info_2 is None:
        log("WARN", "余额刷新失败，无法比较余额")
    elif first_balance != second_balance:
        log("INFO", f"余额发生变化: {first_balance} → {second_balance}")
    else:
        log("INFO", f"余额未变化: {first_balance}")

    message = (
        f"🎁 <b>Anyrouter 签到成功或今日已签到</b>\n\n"
        f"👤 登录账户: {html.escape(USER_ID)}\n"
        f"💰 签到前余额: {first_balance}\n"
        f"💰 当前余额: {second_balance}\n"
        f"⏱️ 登录时间: {now_str}"
    )
    send_telegram(message)
    log("INFO", "=== 脚本执行完毕 ===")


def main():
    try:
        run_checkin()
    except KeyboardInterrupt:
        log("WARN", "用户中断")
        sys.exit(130)
    except CheckinError as exc:
        error_msg = str(exc)
        log("ERROR", error_msg)
        send_telegram(
            f"❌ <b>Anyrouter 签到失败</b>\n"
            f"👤 账户: {html.escape(USER_ID)}\n"
            f"⏱️ 时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"📝 原因: {html.escape(error_msg)}"
        )
        sys.exit(1)
    except Exception as exc:
        # 未知异常只记录类型，避免回显请求头或凭据。
        error_msg = f"脚本异常（{type(exc).__name__}），请检查浏览器和运行环境"
        log("ERROR", error_msg)
        send_telegram(f"❌ <b>Anyrouter 脚本异常</b>\n📝 {html.escape(error_msg)}")
        sys.exit(1)


if __name__ == "__main__":
    main()
