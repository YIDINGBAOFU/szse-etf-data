#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GitHub Actions 失败邮件通知。

设计约束（安全红线）：
1. 发件凭据只从环境变量读取（MAIL_USERNAME / MAIL_PASSWORD，来自仓库 Secrets），
   本文件不包含、也不允许写入任何授权码明文。
2. 日志中禁止输出授权码；异常信息只打印类型与服务器响应码。
3. 仅在 workflow 判定失败时被调用；--test 用于单独验证发信链路。

用法：
    python scripts/notify_failure.py           # 真实失败通知
    python scripts/notify_failure.py --test    # 发信链路验证（无真实失败，正文标注测试）
"""

import json
import os
import smtplib
import ssl
import sys
import urllib.request
from email.header import Header
from email.mime.text import MIMEText
from email.utils import formataddr

SMTP_HOST = "smtp.qq.com"
SMTP_PORT = 465

EVENT_CN = {
    "schedule": "定时任务 (schedule)",
    "workflow_dispatch": "手动触发 (workflow_dispatch)",
    "push": "代码推送 (push)",
    "pull_request": "PR (pull_request)",
    "repository_dispatch": "外部触发 (repository_dispatch)",
}


def env(name, default=""):
    return (os.environ.get(name) or default).strip()


def fetch_failed_steps(repo, run_id, token):
    """通过 REST API 读取本次 run 的 job/step 级结论，返回失败步骤描述列表。"""
    if not token:
        return ["（未拿到 GH_TOKEN，无法查询 step 级结论）"], False
    url = f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "actions-notify-failure",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [f"（查询失败步骤出错：{type(exc).__name__}）"], False

    out, found = [], False
    for job in data.get("jobs", []):
        conclusion = job.get("conclusion")
        if conclusion not in ("failure", "timed_out"):
            continue
        found = True
        bad_steps = [s.get("name") for s in job.get("steps", [])
                     if s.get("conclusion") == "failure"]
        if bad_steps:
            for name in bad_steps:
                out.append(f"{job.get('name')} → {name}")
        else:
            out.append(f"{job.get('name')} → （作业级失败，无单个失败步骤）")
    if not out:
        out = ["（API 未返回 failure 状态的作业，可能失败原因在作业启动阶段）"]
    return out, found


def build_message(test_mode):
    repo = env("GITHUB_REPOSITORY", "(未知仓库)")
    workflow = env("GITHUB_WORKFLOW", "(未知工作流)")
    event = env("GITHUB_EVENT_NAME", "(未知)")
    branch = env("GITHUB_REF_NAME", env("GITHUB_REF", "(未知)"))
    run_id = env("GITHUB_RUN_ID", "0")
    run_number = env("GITHUB_RUN_NUMBER", "?")
    sha = env("GITHUB_SHA", "")
    actor = env("GITHUB_ACTOR", "(未知)")
    server = env("GITHUB_SERVER_URL", "https://github.com")
    run_url = f"{server}/{repo}/actions/runs/{run_id}"

    event_text = EVENT_CN.get(event, event)
    if test_mode:
        steps = ["（链路验证：无真实失败步骤）"]
        subject = f"[Actions 通知链路测试] {repo} · {workflow}"
        head = "这是一封发信链路验证邮件，用于确认 GitHub Actions 能够通过 smtp.qq.com 正常发信。\n"
    else:
        steps, _ = fetch_failed_steps(repo, run_id, env("GH_TOKEN"))
        subject = f"[Actions 失败] {repo} · {workflow}"
        head = "GitHub Actions 运行失败，请及时处理。\n"

    lines = [
        head,
        f"仓库：{repo}",
        f"工作流：{workflow}",
        f"触发事件：{event_text}",
        f"分支：{branch}",
        f"提交：{sha[:7] if sha else '(未知)'}",
        f"触发者：{actor}",
        f"运行编号：#{run_number}（run_id={run_id}）",
        f"运行链接：{run_url}",
        "",
        "失败步骤：",
    ]
    lines += [f"  - {s}" for s in steps]
    lines += ["", "--", "本邮件由 GitHub Actions 自动发送，请勿直接回复。"]
    body = "\n".join(lines)
    return subject, body, run_url


def main():
    test_mode = "--test" in sys.argv
    mail_from = env("MAIL_USERNAME")
    mail_pass = env("MAIL_PASSWORD")
    mail_to = env("MAIL_TO") or mail_from

    if not mail_from or not mail_pass:
        print("::error::缺少 MAIL_USERNAME / MAIL_PASSWORD（仓库 Secrets 未配置），无法发送通知")
        return 2

    subject, body, run_url = build_message(test_mode)
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = formataddr((str(Header("GitHub Actions 通知机器人", "utf-8")), mail_from))
    msg["To"] = mail_to

    print(f"收件人：{mail_to}")
    print(f"主题：{subject}")
    print(f"运行链接：{run_url}")

    context = ssl.create_default_context()
    try:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, timeout=40, context=context) as smtp:
            smtp.login(mail_from, mail_pass)
            refused = smtp.sendmail(mail_from, [mail_to], msg.as_string())
            code, _ = smtp.noop()
    except smtplib.SMTPAuthenticationError as exc:
        # 只打印响应码，绝不打印任何凭据内容
        code = getattr(exc, "smtp_code", "?")
        print(f"::error::SMTP 认证失败（code={code}），请检查 MAIL_USERNAME 与授权码是否正确、是否已开通 SMTP 服务")
        return 1
    except smtplib.SMTPException as exc:
        print(f"::error::SMTP 发送失败：{type(exc).__name__}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"::error::邮件发送异常：{type(exc).__name__}")
        return 1

    if refused:
        print(f"::error::部分收件人被拒绝：{list(refused.keys())}")
        return 1

    print(f"发送成功：服务器响应码 {code}（250 表示 SMTP 接受投递）")
    if code != 250:
        print("::error::服务器响应码非 250，请检查")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
