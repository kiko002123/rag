"""Generate synthetic Word cases for the expanded RAG evaluation."""

import argparse
from pathlib import Path

from docx import Document

CASES = (
    (
        "SYN-101",
        "巡检工单附件上传失败",
        "反向代理提示上传体积超限",
        (
            "适用条件为巡检系统上传工单附件时明确返回 HTTP 413，同一工单的小附件可以上传。",
            "先核对失败附件的文件大小。然后核对巡检系统上传入口的请求体积限制，对照失败附件是否超过该限制。使用符合要求的小附件复核。",
        ),
    ),
    (
        "SYN-102",
        "泵站监控遥测离线",
        "同一网关下多个测点无实时数据",
        (
            "适用条件为泵站监控页面显示同一台遥测网关下多个测点同时离线。",
            "先核对该网关的最后心跳时间。再确认同一网关下其他测点是否也没有实时数据，判断异常是否集中在同一个网关。",
        ),
    ),
    (
        "SYN-103",
        "内部通知邮件发送失败",
        "只对外部邮箱发送失败",
        (
            "适用条件为内部通知邮件能到达内部收件人，同一模板向外部域名发信时被拒绝。",
            "先查看该次邮件的退信原因，再核对通知平台是否允许向该收件域名发送。用内部测试地址对照。",
        ),
    ),
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=True)
    for case_id, title, section, paragraphs in CASES:
        path = args.directory / f"{case_id}.docx"
        doc = Document()
        doc.add_paragraph(title, style="Title")
        doc.add_heading(section, level=1)
        for paragraph in paragraphs:
            doc.add_paragraph(paragraph)
        with path.open("xb") as stream:
            doc.save(stream)
        print(path.name)


if __name__ == "__main__":
    main()
