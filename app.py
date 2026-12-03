import os
from datetime import date
import json
import sqlite3
from pathlib import Path
from contextlib import closing

os.environ["GRADIO_ANALYTICS_ENABLED"] = "False"


def shares(amount, members):
    each, extra = divmod(amount, len(members))
    return {name: each + int(i < extra) for i, name in enumerate(members)}


def settle(names, expenses, repayments=()):
    paid = dict.fromkeys(names, 0)
    owed = dict.fromkeys(names, 0)
    for item, payer, amount, members in expenses:
        paid[payer] += amount
        for person, part in shares(amount, members).items():
            owed[person] += part

    balance = {n: paid[n] - owed[n] for n in names}
    for person, payer, amount in repayments:
        balance[person] += amount
        balance[payer] -= amount
    totals = [[n, paid[n], owed[n], max(balance[n], 0), max(-balance[n], 0)] for n in names]
    receivers = [person for person in names if balance[person] > 0]
    payments = []
    for person in names:
        while balance[person] < 0:
            receiver = receivers[-1]
            amount = min(-balance[person], balance[receiver])
            payments.append(f"{person} → {receiver}　{amount:,}円")
            balance[person] += amount
            balance[receiver] -= amount
            if balance[receiver] == 0:
                receivers.pop()
    return totals, sum(paid.values()), "\n".join(payments) or "送金は不要です。"


DB = Path(__file__).with_name("trips.sqlite3")


def connect():
    db = sqlite3.connect(DB)
    db.execute("CREATE TABLE IF NOT EXISTS trips (title TEXT PRIMARY KEY, names TEXT)")
    db.execute("CREATE TABLE IF NOT EXISTS costs (id INTEGER PRIMARY KEY, trip TEXT, item TEXT, payer TEXT, amount INTEGER, members TEXT, photo BLOB)")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("CREATE TABLE IF NOT EXISTS receipts (id INTEGER PRIMARY KEY, cost INTEGER REFERENCES costs(id) ON DELETE CASCADE, image BLOB NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS repayments (cost INTEGER REFERENCES costs(id) ON DELETE CASCADE, person TEXT, amount INTEGER NOT NULL, PRIMARY KEY(cost,person))")
    columns = {row[1] for row in db.execute("PRAGMA table_info(trips)")}
    if "trip_date" not in columns:
        db.execute("ALTER TABLE trips ADD COLUMN trip_date TEXT")
    if "updated" not in columns:
        db.execute("ALTER TABLE trips ADD COLUMN updated INTEGER")
    return db


ORDERS = {"追加順": "rowid DESC", "旅行日順": "trip_date IS NULL, trip_date, rowid DESC",
          "更新順": "updated DESC, rowid DESC", "名前順": "title COLLATE NOCASE"}

def trip_list(order):
    with closing(connect()) as db:
        return [row[0] for row in db.execute("SELECT title FROM trips ORDER BY " + ORDERS[order])]


def overview(db, title):
    names = json.loads(db.execute("SELECT names FROM trips WHERE title=?", (title,)).fetchone()[0])
    expenses, rows = [], []
    for key, item, payer, amount, members, attached in db.execute(
        "SELECT id,item,payer,amount,members,(photo IS NOT NULL)+(SELECT count(*) FROM receipts WHERE cost=costs.id) FROM costs WHERE trip=? ORDER BY id", (title,)
    ):
        members = json.loads(members)
        expenses.append((item, payer, amount, members))
        rows.append([item, payer, amount, "、".join(members), f"{attached}枚"])
    repayments = db.execute("SELECT r.person,c.payer,r.amount FROM repayments r JOIN costs c ON c.id=r.cost WHERE c.trip=?", (title,))
    return names, rows, settle(names, expenses, repayments)


class InputProblem(ValueError):
    pass


def repayment_details(db, title, key):
    row = db.execute("SELECT payer,amount,members FROM costs WHERE trip=? AND id=?", (title,key)).fetchone()
    if not row:
        raise InputProblem("支払いを選んでください。")
    payer, amount, members = row
    parts = shares(amount, json.loads(members))
    recorded = dict(db.execute("SELECT person,amount FROM repayments WHERE cost=?", (key,)))
    rows = []
    for person, part in parts.items():
        paid = part if person == payer else recorded.get(person, 0)
        rows.append([person,part,paid,part-paid])
    return payer, parts, rows


def record_repayment(title,key,person,value):
    with closing(connect()) as db, db:
        db.execute("BEGIN IMMEDIATE")
        payer, parts, _ = repayment_details(db,title,key)
        if person not in parts or person == payer:
            raise InputProblem("立替者に返した人を選んでください。")
        if value is None or not 0 <= value <= parts[person] or value != int(value):
            raise InputProblem(f"支払済み累計は0～{parts[person]}円の整数で入力してください。")
        db.execute("DELETE FROM repayments WHERE cost=? AND person=?", (key,person))
        if value:
            db.execute("INSERT INTO repayments VALUES (?,?,?)",(key,person,int(value)))
        db.execute("UPDATE trips SET updated=(SELECT COALESCE(MAX(updated),0)+1 FROM trips) WHERE title=?",(title,))
        _, _, rows = repayment_details(db,title,key)
        return rows, *overview(db,title)[2]


def main():
    import gradio as gr
    from PIL import Image, ImageOps
    from io import BytesIO

    def open_trip(title, people=None, travel_date="", editing=False):
        title = (title or "").strip()
        if not title:
            raise InputProblem("旅行名を入力してください。")
        with closing(connect()) as db, db:
            exists = db.execute("SELECT 1 FROM trips WHERE title=?", (title,)).fetchone()
            if people is not None:
                try:
                    travel_date = date.fromisoformat(travel_date.strip()).isoformat() if travel_date.strip() else None
                except ValueError:
                    raise InputProblem("旅行日は 2026-12-03 の形式で入力してください。")
                names = people.split()
                if len(names) < 2 or len(set(names)) != len(names):
                    raise InputProblem("異なる名前を空白区切りで2人以上入力してください。")
                if editing:
                    for payer, members_json in db.execute("SELECT payer,members FROM costs WHERE trip=?", (title,)):
                        if payer not in names or not set(json.loads(members_json)).issubset(names):
                            raise InputProblem("保存済みの支払いに含まれる人はメンバーに残してください。")
                    db.execute("UPDATE trips SET names=?,trip_date=?,updated=(SELECT COALESCE(MAX(updated),0)+1 FROM trips) WHERE title=?", (json.dumps(names),travel_date,title))
                elif exists:
                    raise InputProblem("同じ名前の旅行があります。別の旅行名を入力してください。")
                else:
                    db.execute("INSERT INTO trips(title,names,trip_date,updated) SELECT ?,?,?,COALESCE(MAX(updated),0)+1 FROM trips", (title,json.dumps(names),travel_date))
            elif not exists:
                raise InputProblem("旅行を選んでください。")
            saved_date = db.execute("SELECT trip_date FROM trips WHERE title=?", (title,)).fetchone()[0] or ""
            options = edit_options(db,title)
            names, rows, summary = overview(db, title)
        return (gr.update(visible=False), gr.update(visible=False), gr.update(visible=False), gr.update(visible=True), " ".join(names), saved_date, title, f"{title}（{len(names)}人）　" + "・".join(names), gr.update(choices=names, value=names[0]),
                gr.update(choices=names, value=names), rows, *summary,
                [], None, "", None, f"保存済み：{len(rows)}件", options, options, [], gr.update(choices=[],value=None), None)

    def edit_options(db, title):
        choices = [(f"{key}. {name}（{amount:,}円）", str(key)) for key,name,amount in
                   db.execute("SELECT id,item,amount FROM costs WHERE trip=? ORDER BY id",(title,))]
        return gr.update(choices=choices,value=None)

    def load_payment(title,key):
        if not key:
            return "", gr.skip(), None, gr.skip(), [], None
        with closing(connect()) as db:
            row = db.execute("SELECT item,payer,amount,members FROM costs WHERE trip=? AND id=?", (title,key)).fetchone()
        if not row:
            raise InputProblem("修正する支払いを選んでください。")
        return row[0], row[1], row[2], json.loads(row[3]), view(title,key), None

    def recalculate(title):
        with closing(connect()) as db:
            _, _, summary = overview(db,title)
        return summary

    def change(title, item="", payer=None, amount=None, members=None, photo=None, undo=False, edit_key=None, editing=False):
        if not title:
            raise InputProblem("先に旅行を開いてください。")
        with closing(connect()) as db, db:
            if undo:
                db.execute("DELETE FROM costs WHERE id=(SELECT MAX(id) FROM costs WHERE trip=?)", (title,))
            else:
                names = json.loads(db.execute("SELECT names FROM trips WHERE title=?", (title,)).fetchone()[0])
                members = [name for name in names if name in (members or [])]
                if not item.strip() or not members or payer not in names:
                    raise InputProblem("内容・立替者・参加者を指定してください。")
                if amount is None or not 0 < amount <= 10**9 or amount != int(amount):
                    raise InputProblem("金額は1円から10億円までの整数で入力してください。")
                if editing:
                    prior = db.execute("SELECT payer FROM costs WHERE trip=? AND id=?", (title,edit_key)).fetchone()
                    parts = shares(int(amount), members)
                    for who, returned in db.execute("SELECT person,amount FROM repayments WHERE cost=?", (edit_key,)):
                        if not prior or prior[0] != payer or returned > parts.get(who,0):
                            raise InputProblem("先に該当する人の支払済み累計を修正してください。")
                    changed = db.execute("UPDATE costs SET item=?,payer=?,amount=?,members=? WHERE id=? AND trip=?",
                                         (item.strip(),payer,int(amount),json.dumps(members),edit_key,title))
                    if not changed.rowcount:
                        raise InputProblem("修正する支払いを選んでください。")
                    cost = edit_key
                else:
                    cost = db.execute("INSERT INTO costs(trip,item,payer,amount,members) VALUES (?,?,?,?,?)",
                                      (title,item.strip(),payer,int(amount),json.dumps(members))).lastrowid
                for path in photo or []:
                    try:
                        with Image.open(path) as im:
                            im = ImageOps.exif_transpose(im).convert("RGB")
                            im.thumbnail((2400, 3200))
                            buf = BytesIO()
                            im.save(buf, "JPEG", quality=90)
                            db.execute("INSERT INTO receipts(cost,image) VALUES (?,?)", (cost, buf.getvalue()))
                    except (OSError, ValueError, Image.DecompressionBombError):
                        raise InputProblem("写真を読み込めません。JPEGまたはPNGを選んでください。")
            db.execute("UPDATE trips SET updated=(SELECT COALESCE(MAX(updated),0)+1 FROM trips) WHERE title=?", (title,))
            options = edit_options(db,title)
            _, rows, summary = overview(db, title)
        notice = f"保存済み：{len(rows)}件" if undo else f"「{item.strip()}」{int(amount):,}円を保存しました（合計{len(rows)}件）。"
        return rows, *summary, [], None, "", None, notice, options, options, [], gr.update(choices=[],value=None), None

    def view(title, key):
        with closing(connect()) as db:
            row = db.execute("SELECT photo FROM costs WHERE trip=? AND id=?", (title,key)).fetchone()
            images = [row[0]] if row and row[0] else []
            if row:
                images.extend(blob for blob, in db.execute("SELECT image FROM receipts WHERE cost=? ORDER BY id", (key,)))
        return [(Image.open(BytesIO(blob)).copy(), f"{i}枚目") for i, blob in enumerate(images, 1)]

    def handle(action, outputs):
        def run(*args):
            try:
                value = action(*args)
                values = (value,) if len(outputs) == 1 else tuple(value)
                return (*values, gr.update(value="", visible=False))
            except InputProblem as error:
                message = str(error)
            except Exception as error:
                import traceback
                traceback.print_exc()
                message = f"処理を完了できませんでした（{type(error).__name__}）。"
            return (*(gr.skip() for _ in outputs), gr.update(value=message, visible=True))
        return run

    with gr.Blocks() as app:
        gr.Markdown("# 旅行の立替精算")
        gr.HTML('<a href="./" target="_self">画面を開き直す</a>')
        warning = gr.Textbox(label="お知らせ", interactive=False, visible=False)
        active = gr.State("")
        saved = gr.State(trip_list("追加順"))
        with gr.Column() as home:
            order = gr.Dropdown(choices=list(ORDERS), value="追加順", label="並び順", interactive=True)
            listing = gr.Column()
            new = gr.Button("＋ 旅行を新規追加")
        with gr.Column(visible=False) as setup:
            title = gr.Textbox(label="新しい旅行名")
            trip_date = gr.Textbox(label="旅行日（任意・YYYY-MM-DD）")
            people = gr.Textbox(label="参加者（空白区切り）")
            begin = gr.Button("保存して旅行を開く")
            cancel = gr.Button("戻る")
        with gr.Column(visible=False) as detail:
            back = gr.Button("← 旅行一覧")
            with gr.Group(elem_id="trip-summary"):
                status = gr.Textbox(label="旅行名・人数・メンバー", interactive=False)
                gear = gr.Button("⚙", elem_id="trip-settings", size="sm")
            with gr.Column(visible=False) as settings:
                close_settings = gr.Button("設定を閉じる", size="sm")
                edit_date = gr.Textbox(label="旅行日（任意・YYYY-MM-DD）")
                edit_people = gr.Textbox(label="参加者（空白区切り）")
                save_people = gr.Button("設定を保存")
            gr.Markdown("### 支払い一覧", elem_classes=["trip-section-heading"])
            history = gr.Dataframe(headers=["項目名","立替者","金額（円）","参加者","明細"], interactive=False)
            with gr.Accordion("支払いの追加・修正", open=False):
                edit_key = gr.Dropdown(choices=[],label="確認・修正する支払い（新規追加は空欄）",interactive=True)
                item = gr.Textbox(label="内容")
                amount = gr.Number(label="金額（円）")
                payer = gr.Dropdown(choices=[], label="立替者")
                members = gr.CheckboxGroup(choices=[], label="費用を分ける人（端数は登録順に1円ずつ負担）")
                preview = gr.Gallery(label="保存済みの明細", interactive=False)
                photo = gr.File(label="レシート・注文履歴・支払明細のスクショ（複数選択可）", file_count="multiple", file_types=[".jpg",".jpeg",".png"], type="filepath")
                add = gr.Button("支払いを保存")
                update_cost = gr.Button("選んだ支払いを更新")
                notice = gr.Textbox(label="保存状況", interactive=False)
                undo = gr.Button("最後の支払いを写真ごと取り消す")
            with gr.Accordion("各支払いの支払済み額", open=False):
                repay_key = gr.Dropdown(choices=[],label="支払い",interactive=True)
                ledger = gr.Dataframe(headers=["名前","負担額","支払済み","残額"],interactive=False)
                who = gr.Dropdown(choices=[],label="立替者へ返した人",interactive=True)
                value = gr.Number(label="この人が返した累計額（円）")
                record = gr.Button("支払済み額を保存")
            gr.Markdown("### この旅行の精算まとめ", elem_classes=["trip-section-heading"])
            recalc = gr.Button("保存済みの支払いで再計算")
            total = gr.Number(label="旅行全体の支払額（円）", interactive=False)
            totals = gr.Dataframe(headers=["名前","立て替えた額","本人の負担額","受け取る額","追加で払う額"], interactive=False)
            result = gr.Textbox(label="誰から誰へ支払うか", interactive=False)
        outputs = [history,totals,total,result,preview,photo,item,amount,notice,edit_key,repay_key,ledger,who,value]
        opened = [settings,home,setup,detail,edit_people,edit_date,active,status,payer,members]+outputs
        def bind(event, action, inputs, outputs):
            event(handle(action, outputs), inputs, [*outputs, warning], show_progress="hidden")

        gear.click(lambda: gr.update(visible=True), None, settings, show_progress="hidden")
        close_settings.click(lambda: gr.update(visible=False), None, settings, show_progress="hidden")
        bind(begin.click,open_trip,[title,people,trip_date],opened)
        bind(order.input,trip_list,order,[saved])
        bind(app.load,trip_list,order,[saved])
        with listing:
            @gr.render(inputs=saved)
            def show_trips(titles):
                for name in titles:
                    button = gr.Button(name, key=("trip",name))
                    def click_trip(selected=name):
                        return open_trip(selected)
                    bind(button.click,click_trip,[],opened)

        bind(save_people.click,lambda t,n,d: open_trip(t,n,d,True),[active,edit_people,edit_date],opened)
        bind(new.click,lambda: (gr.update(visible=False),gr.update(visible=True),"","",""),None,[home,setup,title,people,trip_date])
        def go_home(order):
            return gr.update(visible=True),gr.update(visible=False),gr.update(visible=False),trip_list(order),""
        for button in (back,cancel):
            bind(button.click,go_home,order,[home,setup,detail,saved,active])
        def add_payment(t,i,p,a,m,f,key):
            if key:
                raise InputProblem("修正は「選んだ支払いを更新」を押してください。")
            return change(t,i,p,a,m,f)
        bind(add.click,add_payment,[active,item,payer,amount,members,photo,edit_key],outputs)
        bind(edit_key.input,load_payment,[active,edit_key],[item,payer,amount,members,preview,photo])
        bind(update_cost.click,lambda t,i,p,a,m,f,k: change(t,i,p,a,m,f,edit_key=k,editing=True),
             [active,item,payer,amount,members,photo,edit_key],outputs)
        def show_repayments(title,key):
            with closing(connect()) as db:
                payer, parts, rows = repayment_details(db,title,key)
            return rows, gr.update(choices=[n for n in parts if n != payer],value=None), None
        def paid_amount(title,key,person):
            with closing(connect()) as db:
                _, _, rows = repayment_details(db,title,key)
            return next((paid for name,part,paid,left in rows if name == person), None)
        bind(repay_key.input,show_repayments,[active,repay_key],[ledger,who,value])
        bind(who.input,paid_amount,[active,repay_key,who],[value])
        bind(record.click,record_repayment,[active,repay_key,who,value],[ledger,totals,total,result])
        bind(recalc.click,recalculate,active,[totals,total,result])
        bind(undo.click,lambda t: change(t,undo=True),active,outputs)
    css = """
    .trip-section-heading { border-top: 2px solid var(--border-color-primary, #888); margin-top: 18px; padding-top: 14px; }
    #trip-summary { position: relative; }
    #trip-summary label { padding-right: 3rem; }
    #trip-settings { position: absolute; top: 3px; right: 5px; z-index: 2;
                     width: 32px; min-width: 32px; height: 30px; padding: 0;
                     font-size: 20px; line-height: 1; }
    """
    app.launch(css=css,server_name="127.0.0.1",share=False,inbrowser=True,show_error=True)


if __name__ == "__main__":
    main()
