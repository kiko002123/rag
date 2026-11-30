"""Generate the five synthetic DOCX acceptance fixtures for P2."""

import argparse
import base64
import io
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jXBQAAAAASUVORK5CYII="
)


def assign(paragraph, name: str, value: int, *, numbering: bool = False) -> None:
    properties = paragraph._p.get_or_add_pPr()
    if numbering:
        properties = properties.get_or_add_numPr()
    option = OxmlElement(f"w:{name}")
    option.set(qn("w:val"), str(value))
    properties.append(option)


def save(document, directory: Path, name: str) -> None:
    with (directory / name).open("xb") as stream:
        document.save(stream)


def make_fixtures(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    document = Document()
    document.add_paragraph("处理步骤", style="List Number")
    document.add_paragraph("先确认蓝色指示灯。")
    assign(document.add_paragraph("备用检查"), "outlineLvl", 1)
    document.add_paragraph("再观察测试继电器。")
    save(document, directory, "01-编号标题.docx")

    document = Document()
    document.add_heading("排查思路", 1)
    document.add_paragraph("检查试验电源。", style="List Number")
    assign(document.add_paragraph("再查看端子标志。", style="List Number"), "ilvl", 1, numbering=True)
    save(document, directory, "02-嵌套列表.docx")

    document = Document()
    document.add_heading("文档属性", 1)
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "文档编号", "SYN-P2-003"
    table.cell(1, 0).text, table.cell(1, 1).text = "发布状态", "已发布"
    document.add_heading("处理步骤", 1)
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "测点", "说明"
    table.cell(1, 0).text, table.cell(1, 1).text = "试验探头", "记录标尺读数"
    save(document, directory, "03-属性和表格.docx")

    document = Document()
    document.add_heading("问题描述", 1)
    paragraph = document.add_paragraph("试验装置照片见下图。")
    paragraph.add_run().add_picture(io.BytesIO(PNG))
    save(document, directory, "04-嵌入图片.docx")

    document = Document()
    document.add_heading("空章节", 1)
    document.add_paragraph("处理步骤")
    document.add_paragraph("（待填写）")
    document.add_paragraph("三、未命名分类")
    save(document, directory, "05-空章节与占位符.docx")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    make_fixtures(parser.parse_args().directory)


if __name__ == "__main__":
    main()
