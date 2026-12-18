"""Build a compact report from the actual calculation tables and figures."""

from decimal import Decimal
import re
from docx.oxml import OxmlElement
from docx.text.paragraph import Paragraph
from docx.table import Table
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_TAB_ALIGNMENT
from docx.shared import Cm, Pt
from .word_contents import W,rebuild_contents,format_contents_styles
from .word_layout import mark_table_rows

def text(node):
    return ''.join(t.text or '' for t in node.iter(W+'t')).strip()

def compact_report(doc):
    body=doc._element.body
    original=list(body)
    tables=body.findall(W+'tbl')
    def find(prefix):
        return next((n for n in original if n.tag==W+'p' and text(n).startswith(prefix)), None)
    data={t.cells[1].text.strip():t.cells[-1].text.strip() for t in Table(tables[0],doc).rows[1:]}
    def value(key): return data.get(key,'—')
    n=next((text(n) for n in original if text(n).startswith('В таблицах приведены только основные сечения')),None)
    figures=[node for node in original if node.tag==W+'p' and node.find('.//'+W+'drawing') is not None]
    refs=[text(n) for n in original[next(i for i,n in enumerate(original) if n.tag==W+'p' and text(n)=='СПИСОК ИСПОЛЬЗОВАННЫХ ИСТОЧНИКОВ' and n.find(W+'pPr/'+W+'pStyle').get(W+'val')=='a')+1:] if n.tag==W+'p' and text(n)]
    summary={key:text(node) for key,prefix in {
      'loss':'Суммарные гидравлические потери', 'check':'Максимальные потери давления составили',
      'co2':'Излучательная способность углекислого газа', 'feed':'Давление на входе. Вход',
    }.items() if (node:=find(prefix)) is not None}
    toc=find('СОДЕРЖАНИЕ')
    entries=[p for p in original if p.tag==W+'p' and p.find(W+'pPr/'+W+'pStyle') is not None
             and p.find(W+'pPr/'+W+'pStyle').get(W+'val') in ('11','21')]
    section=body.find(W+'sectPr')
    for node in original:
        if node is not section:
            body.remove(node)
    section.addprevious(toc)
    for entry in entries:
        section.addprevious(entry)
    def para(s,style='a0',*,new=False,keep=False):
        e=OxmlElement('w:p')
        section.addprevious(e)
        p=Paragraph(e,doc)
        p.style=next(x for x in doc.styles if x.style_id==style)
        fmt=p.paragraph_format
        fmt.keep_with_next=keep
        fmt.page_break_before=new
        fmt.space_after=Pt(0)
        fmt.space_before=Pt(7) if style!='a0' else Pt(0)
        fmt.line_spacing=1.5
        fmt.first_line_indent=Cm(0) if style in ('a','a5') else Cm(1.25)
        p.alignment=WD_ALIGN_PARAGRAPH.CENTER if style=='a' else (WD_ALIGN_PARAGRAPH.JUSTIFY if style=='a0' else WD_ALIGN_PARAGRAPH.LEFT)
        p.add_run(s).bold=style in ('a','1','2')
        return p
    def title(s): para(s,'1',keep=True)
    def equation(expr,i):
        p=para('',keep=True)
        p.alignment=WD_ALIGN_PARAGRAPH.LEFT
        f=p.paragraph_format
        f.first_line_indent=Pt(0)
        f.space_before=f.space_after=Pt(14)
        f.tab_stops.add_tab_stop(Cm(8.25),WD_TAB_ALIGNMENT.CENTER)
        f.tab_stops.add_tab_stop(Cm(16.5),WD_TAB_ALIGNMENT.RIGHT)
        p.add_run(f'\t{expr}\t({i})')
    def fig(i,caption):
        node=figures[i-1]
        section.addprevious(node)
        p=Paragraph(node,doc)
        p.alignment=WD_ALIGN_PARAGRAPH.CENTER
        f=p.paragraph_format
        f.keep_with_next=True
        f.keep_together=True
        f.first_line_indent=f.left_indent=f.right_indent=Pt(0)
        for extent in node.xpath('.//*[local-name()="extent" or local-name()="ext"]'):
            if extent.get('cx') and extent.get('cy'):
                x,y=int(extent.get('cx')),int(extent.get('cy'))
                factor=min(1,Cm(15.7)/x,Cm(8)/y)
                extent.set('cx',str(round(x*factor)));extent.set('cy',str(round(y*factor)))
        p=para(f'Рисунок {i} — {caption}','a5')
        p.alignment=WD_ALIGN_PARAGRAPH.CENTER
    headers=[
        ('Параметр','Единица','Значение'),
        ('№ сеч.','x, м','D, м','D/Dкр','F, м²','F/Fкр','Δx, м','Δs, м','ΔS, м²','№ уч.'),
        ('Параметр','Значение'),
        ('№ сеч.','Число рёбер','Шаг, мм','Номин. шаг, мм','Площадь, м²','dг, мм','D₀,₅h, м','kₙ'),
        ('№ сеч.','x, м','λ','β','S','Tст/T₀','qконв, МВт/м²','qл, МВт/м²','qΣ, МВт/м²'),
        ('№ сеч.','Tохл, К','Δcₚ, 10⁻⁴ %','cₚ, Дж/(кг·К)','λ, Вт/(м·К)','μ, мкПа·с'),
        ('№ сеч.','Kохл','u, м/с','α, кВт/(м²·К)','E','ηр'),
        ('№ сеч.','x, м','Tст,г, К','Tг, К'),
        ('№ сеч.','x, м','S','qконв, МВт/м²','qΣ, МВт/м²','Tохл, К','Tст,г, К','Tст,охл, К'),
        ('№ сеч.','Re','10³ Δ/dг','Reгр','ζ','l, мм','Δp, кПа')]
    def tbl(i,caption):
        para(caption,'a5',keep=True)
        node=tables[i]
        section.addprevious(node)
        if i==0:
            grid=node.find(W+'tblGrid')
            for index in (2,0): grid.remove(grid[index])
            for row in node.findall(W+'tr'):
                for index in (2,0): row.remove(row.findall(W+'tc')[index])
            widths=[Cm(x) for x in (10.4,2.4,3.7)]
            for column,width in zip(grid,widths): column.set(W+'w',str(width.twips))
            for row in node.findall(W+'tr'):
                for cell,width in zip(row.findall(W+'tc'),widths):
                    cell.find(W+'tcPr/'+W+'tcW').set(W+'w',str(width.twips))
        table=Table(node,doc)
        for row in table.rows:
            # Remove template row anchors. The renderer measures the compact table afresh.
            for el in list(row._tr.iter(W+'bookmarkStart'))+list(row._tr.iter(W+'bookmarkEnd')):
                el.getparent().remove(el)
        if i not in (0,2):
            node.remove(table.rows[1]._tr)
        for cell, label in zip(table.rows[0].cells,headers[i],strict=True):
            cell.text=label
        for ri,row in enumerate(table.rows):
            if ri:
                for column, exponent in {4:{6:-6,7:-6,8:-6},5:{2:4},8:{3:-6,4:-6},
                                         9:{1:0,2:3,3:0,5:3,6:3}}.get(i,{}).items():
                    cell=row.cells[column]
                    value=cell.text.strip()
                    if value and value!='—':
                        mw=format(Decimal(value.replace(',','.')).scaleb(exponent).normalize(),'f')
                        cell.text=mw.replace('.',',')
            pr=row._tr.get_or_add_trPr()
            header=pr.find(W+'tblHeader')
            if ri==0 and header is None:
                pr.append(OxmlElement('w:tblHeader'))
            elif ri and header is not None:
                pr.remove(header)
            for cell in row.cells:
                for p in cell.paragraphs:
                    for run in p.runs:
                        props=run._r.find(W+'rPr')
                        if props is not None:
                            for child in list(props):
                                if child.tag in {W+'spacing',W+'fitText',W+'w'}:
                                    props.remove(child)
                    p.paragraph_format.space_before=p.paragraph_format.space_after=Pt(0)
                    p.paragraph_format.line_spacing=1
                    p.paragraph_format.first_line_indent=Pt(0)
                    p.alignment=WD_ALIGN_PARAGRAPH.LEFT if (i in (0,2) and len(p.text)>12) else WD_ALIGN_PARAGRAPH.CENTER
                    if ri==0:
                        p.paragraph_format.keep_with_next=True
                        for run in p.runs:run.bold=True
        if i not in (0,2):
            scores=[]
            for column in range(len(headers[i])):
                values=[row.cells[column].text.strip() for row in table.rows[1:]]
                width=max((sum(7 if char.isdigit() else 4 for char in val) for val in values), default=0)
                scores.append(max(28, width+8))
            available=Cm(16.5).twips
            widths=[round(available*score/sum(scores)) for score in scores]
            widths[-1]+=available-sum(widths)
            for column,width in zip(node.find(W+'tblGrid'),widths):
                column.set(W+'w',str(width))
            for row in node.findall(W+'tr'):
                for cell,width in zip(row.findall(W+'tc'),widths):
                    cell.find(W+'tcPr/'+W+'tcW').set(W+'w',str(width))
            table.autofit=False
            props=node.find(W+'tblPr')
            table_width=props.find(W+'tblW')
            table_width.set(W+'type','dxa')
            table_width.set(W+'w',str(available))
            margins=props.find(W+'tblCellMar')
            if margins is None:
                margins=OxmlElement('w:tblCellMar')
                props.append(margins)
            for side in ('left','right'):
                item=margins.find(W+side)
                if item is None:
                    item=OxmlElement('w:'+side)
                    margins.append(item)
                item.set(W+'w','45')
                item.set(W+'type','dxa')
    para('ВВЕДЕНИЕ','a',new=True,keep=True)
    para('Цель расчёта — определить тепловое состояние стенки камеры и оценить потери давления в тракте регенеративного охлаждения. Исходные данные, результаты по характерным сечениям и расчётные графики приведены в соответствующих разделах.')
    if n: para(n)
    title('Исходные данные и расчётная геометрия')
    tbl(0,'Таблица 1 — Исходные данные')
    tbl(2,'Таблица 2 — Размеры тракта охлаждения')
    fig(1,'Расчётная схема камеры и тракта охлаждения')
    tbl(1,'Таблица 3 — Геометрические параметры камеры')
    tbl(3,'Таблица 4 — Геометрические параметры тракта')
    title('Тепловые потоки')
    para('Суммарная плотность теплового потока qΣ складывается из конвективной составляющей qконв и лучистой составляющей qл.')
    equation('qΣ = qконв + qл',1)
    if 'co2' in summary:
        m=re.search(r'и равна\s+([0-9,]+)',summary['co2'])
        if m: para(f'Расчётное значение степени черноты CO₂ равно {m[1]}.')
    tbl(4,'Таблица 5 — Плотность теплового потока по сечениям')
    fig(2,'Расчётные тепловые потоки по длине сопла')
    title('Теплоотдача в тракте охлаждения')
    para('Свойства охладителя, скорость течения и коэффициенты теплоотдачи приведены для соответствующих сечений. Обе части таблицы 6 сопоставляются по номеру сечения.')
    para('Средняя скорость u определяется расходом ṁ, плотностью ρ и проходной площадью F. Число Рейнольдса Re рассчитывается по гидравлическому диаметру dг и динамической вязкости μ.')
    equation('u = ṁ / (ρ · F)',2)
    equation('Re = ρ · u · dг / μ',3)
    tbl(5,'Таблица 6 — Свойства охладителя и теплоотдача')
    tbl(6,'Продолжение таблицы 6')
    title('Температурное состояние стенки')
    tbl(7,'Таблица 7 — Температура огневой стенки и пристеночного газа')
    tbl(8,'Таблица 8 — Температуры стенки и охладителя')
    fig(3,'Уточнённые тепловые потоки по длине сопла')
    fig(4,'Распределение температур по длине сопла')
    title('Гидравлические потери')
    if 'feed' in summary: para(summary['feed'].replace('Давление на входе. Вход —','Давление охладителя на входе —'))
    para('Для сравнения с заданным пределом расчётные потери Δp нормируются на давление в камере pкс.')
    equation('δp = 100 · Δp / pкс',4)
    tbl(9,'Таблица 9 — Гидравлические потери по участкам')
    if 'loss' in summary: para(summary['loss'])
    para('ЗАКЛЮЧЕНИЕ','a',new=True,keep=True)
    para(f'Расчёт выполнен для камеры с давлением {value("Давление в камере сгорания")} МПа. '
         f'Расход охладителя составляет {value("Расход охладителя (Г)")} кг/с.')
    if 'check' in summary: para(summary['check'])
    para(f'В расчёте заданы предельные температуры: {value("Допустимая температура охладителя")} К для охладителя, '
         f'{value("Допустимая температура огневой стенки со стороны газа")} К для горячей поверхности стенки и '
         f'{value("Допустимая температура огневой стенки со стороны охладителя")} К для холодной поверхности.')
    para('СПИСОК ИСПОЛЬЗОВАННЫХ ИСТОЧНИКОВ','a',keep=True)
    for i,ref in enumerate(refs,1): para(f'{i}. {ref}')
    rebuild_contents(body)
    format_contents_styles(doc.styles.element)
    mark_table_rows(body)
