# -*- coding: utf-8 -*-
"""
Sistema Hype Club - Online com Módulo de Clientes, Fiado / Contas em Aberto e PDV Integrado
Compatível com Render, PythonAnywhere, Railway ou Local.
"""

import http.server
import socketserver
import sqlite3
import json
import os
import urllib.parse
from datetime import datetime
import secrets

PORT = int(os.environ.get("PORT", 8080))
DB_NAME = os.environ.get("DB_PATH", "hype_club.db")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "hype123")

ACTIVE_SESSIONS = set()

def dict_factory(cursor, row):
    d = {}
    for idx, col in enumerate(cursor.description):
        d[col[0]] = row[idx]
    return d

def get_db():
    conn = sqlite3.connect(DB_NAME)
    conn.row_factory = dict_factory
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn

def init_db():
    conn = get_db()
    c = conn.cursor()
    
    # 1. Estoque
    c.execute("""
    CREATE TABLE IF NOT EXISTS estoque (
        id TEXT PRIMARY KEY,
        categoria TEXT NOT NULL,
        marca TEXT NOT NULL,
        modelo TEXT NOT NULL,
        cor TEXT NOT NULL,
        tamanho TEXT NOT NULL,
        quantidade INTEGER NOT NULL DEFAULT 0,
        custo REAL NOT NULL DEFAULT 0.0,
        venda REAL NOT NULL DEFAULT 0.0,
        atualizado_em DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 2. Clientes (Pré-cadastro, histórico e limite)
    c.execute("""
    CREATE TABLE IF NOT EXISTS clientes (
        id TEXT PRIMARY KEY,
        nome TEXT NOT NULL,
        contato TEXT,
        cpf_insta TEXT,
        observacoes TEXT,
        criado_em DATETIME DEFAULT CURRENT_TIMESTAMP
    );
    """)

    # 3. Vendas (Com suporte a fiado / pagamento em aberto e status)
    c.execute("""
    CREATE TABLE IF NOT EXISTS vendas (
        id TEXT PRIMARY KEY,
        cliente_id TEXT,
        cliente_nome TEXT NOT NULL DEFAULT 'Cliente Balcão',
        cliente_contato TEXT,
        forma_pagamento TEXT NOT NULL,
        status_pagamento TEXT NOT NULL DEFAULT 'Quitado', -- 'Quitado', 'Em Aberto', 'Parcial'
        subtotal REAL NOT NULL,
        desconto REAL NOT NULL DEFAULT 0.0,
        valor_final REAL NOT NULL,
        valor_pago REAL NOT NULL DEFAULT 0.0,
        data_hora DATETIME DEFAULT CURRENT_TIMESTAMP,
        obs TEXT,
        FOREIGN KEY (cliente_id) REFERENCES clientes (id) ON DELETE SET NULL
    );
    """)

    # 4. Itens da Venda
    c.execute("""
    CREATE TABLE IF NOT EXISTS itens_venda (
        id TEXT PRIMARY KEY,
        venda_id TEXT NOT NULL,
        item_id TEXT NOT NULL,
        quantidade INTEGER NOT NULL,
        preco_unitario REAL NOT NULL,
        subtotal REAL NOT NULL,
        FOREIGN KEY (venda_id) REFERENCES vendas (id) ON DELETE CASCADE,
        FOREIGN KEY (item_id) REFERENCES estoque (id)
    );
    """)

    # 5. Histórico de Baixa / Abatimento de Fiado
    c.execute("""
    CREATE TABLE IF NOT EXISTS pagamentos_fiado (
        id TEXT PRIMARY KEY,
        venda_id TEXT NOT NULL,
        valor REAL NOT NULL,
        forma_pagamento TEXT NOT NULL,
        data_hora DATETIME DEFAULT CURRENT_TIMESTAMP,
        obs TEXT,
        FOREIGN KEY (venda_id) REFERENCES vendas (id) ON DELETE CASCADE
    );
    """)

    # 6. Movimentações Gerais
    c.execute("""
    CREATE TABLE IF NOT EXISTS movimentacoes (
        id TEXT PRIMARY KEY,
        item_id TEXT NOT NULL,
        tipo TEXT NOT NULL,
        quantidade INTEGER NOT NULL,
        data_hora DATETIME DEFAULT CURRENT_TIMESTAMP,
        obs TEXT,
        FOREIGN KEY (item_id) REFERENCES estoque (id) ON DELETE CASCADE
    );
    """)

    # Migração automática simples se tabela já existia sem as novas colunas
    try:
        c.execute("ALTER TABLE vendas ADD COLUMN status_pagamento TEXT DEFAULT 'Quitado';")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE vendas ADD COLUMN valor_pago REAL DEFAULT 0.0;")
    except Exception:
        pass
    try:
        c.execute("ALTER TABLE vendas ADD COLUMN cliente_id TEXT;")
    except Exception:
        pass

    conn.commit()
    conn.close()

class CustomHandler(http.server.SimpleHTTPRequestHandler):
    def end_headers(self):
        self.send_header('Cache-Control', 'no-cache, no-store, must-revalidate')
        self.send_header('Pragma', 'no-cache')
        self.send_header('Expires', '0')
        super().end_headers()

    def is_authenticated(self):
        token = self.headers.get("X-Auth-Token")
        return token in ACTIVE_SESSIONS

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        if path in ["/", "/index.html"]:
            self.path = "/index.html"
            return super().do_GET()

        if path.startswith("/api/"):
            if not self.is_authenticated():
                self.send_json({"status": "unauthorized", "message": "Autenticação necessária."}, status=401)
                return

            conn = get_db()
            if path == "/api/itens":
                items = conn.execute("SELECT * FROM estoque ORDER BY categoria, marca, modelo, cor, tamanho").fetchall()
                conn.close()
                self.send_json(items)
                return

            elif path == "/api/clientes":
                clientes = conn.execute("SELECT * FROM clientes ORDER BY nome ASC").fetchall()
                for cli in clientes:
                    # Calcula total comprado e saldo devedor em aberto
                    vendas_cli = conn.execute("""
                        SELECT COUNT(*) as total_compras, 
                               COALESCE(SUM(valor_final), 0) as total_gasto,
                               COALESCE(SUM(CASE WHEN status_pagamento != 'Quitado' THEN (valor_final - valor_pago) ELSE 0 END), 0) as saldo_devedor
                        FROM vendas WHERE cliente_id = ? OR cliente_nome = ?
                    """, (cli["id"], cli["nome"])).fetchone()
                    cli["total_compras"] = vendas_cli["total_compras"]
                    cli["total_gasto"] = vendas_cli["total_gasto"]
                    cli["saldo_devedor"] = vendas_cli["saldo_devedor"]
                conn.close()
                self.send_json(clientes)
                return

            elif path == "/api/vendas":
                vendas = conn.execute("SELECT * FROM vendas ORDER BY data_hora DESC").fetchall()
                for v in vendas:
                    itens = conn.execute("""
                        SELECT iv.*, e.categoria, e.marca, e.modelo, e.cor, e.tamanho 
                        FROM itens_venda iv
                        LEFT JOIN estoque e ON iv.item_id = e.id
                        WHERE iv.venda_id = ?
                    """, (v["id"],)).fetchall()
                    v["itens"] = itens
                    
                    pagamentos = conn.execute("SELECT * FROM pagamentos_fiado WHERE venda_id = ? ORDER BY data_hora DESC", (v["id"],)).fetchall()
                    v["historico_pagamentos"] = pagamentos
                conn.close()
                self.send_json(vendas)
                return

            elif path == "/api/movimentacoes":
                movs = conn.execute("SELECT * FROM movimentacoes ORDER BY data_hora DESC LIMIT 100").fetchall()
                conn.close()
                self.send_json(movs)
                return

            elif path == "/api/backup":
                items = conn.execute("SELECT * FROM estoque").fetchall()
                clientes = conn.execute("SELECT * FROM clientes").fetchall()
                vendas = conn.execute("SELECT * FROM vendas").fetchall()
                itens_v = conn.execute("SELECT * FROM itens_venda").fetchall()
                pagamentos = conn.execute("SELECT * FROM pagamentos_fiado").fetchall()
                movs = conn.execute("SELECT * FROM movimentacoes").fetchall()
                conn.close()
                backup = {
                    "data": datetime.now().isoformat(),
                    "itens": items,
                    "clientes": clientes,
                    "vendas": vendas,
                    "itens_venda": itens_v,
                    "pagamentos_fiado": pagamentos,
                    "movimentacoes": movs
                }
                self.send_json(backup)
                return

            conn.close()

        return super().do_GET()

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(length) if length > 0 else b'{}'
        
        try:
            data = json.loads(body.decode('utf-8'))
        except Exception:
            data = {}

        if path == "/api/login":
            senha_digitada = data.get("password", "")
            if senha_digitada == ADMIN_PASSWORD:
                token = secrets.token_hex(24)
                ACTIVE_SESSIONS.add(token)
                self.send_json({"status": "success", "token": token})
            else:
                self.send_json({"status": "error", "message": "Senha incorreta."}, status=401)
            return

        if not self.is_authenticated():
            self.send_json({"status": "unauthorized", "message": "Acesso não autorizado."}, status=401)
            return

        conn = get_db()
        c = conn.cursor()

        # 1. CLIENTES (Criar / Editar / Remover)
        if path == "/api/clientes":
            cid = data.get("id")
            nome = (data.get("nome") or "").strip()
            contato = (data.get("contato") or "").strip()
            cpf_insta = (data.get("cpf_insta") or "").strip()
            observacoes = (data.get("observacoes") or "").strip()

            if not nome:
                conn.close()
                self.send_json({"status": "error", "message": "O nome do cliente é obrigatório."}, status=400)
                return

            if cid:
                c.execute("""
                    UPDATE clientes SET nome=?, contato=?, cpf_insta=?, observacoes=? WHERE id=?
                """, (nome, contato, cpf_insta, observacoes, cid))
                cliente_id = cid
            else:
                cliente_id = f"cli_{int(datetime.now().timestamp()*1000)}"
                c.execute("""
                    INSERT INTO clientes (id, nome, contato, cpf_insta, observacoes)
                    VALUES (?, ?, ?, ?, ?)
                """, (cliente_id, nome, contato, cpf_insta, observacoes))

            conn.commit()
            conn.close()
            self.send_json({"status": "success", "id": cliente_id})
            return

        elif path == "/api/clientes/remover":
            cid = data.get("id")
            c.execute("DELETE FROM clientes WHERE id=?", (cid,))
            conn.commit()
            conn.close()
            self.send_json({"status": "success"})
            return

        # 2. VENDAS (PDV com suporte a Fiado / Em Aberto)
        elif path == "/api/vendas":
            cliente_id = data.get("cliente_id")
            cliente_nome = (data.get("cliente_nome") or "Cliente Balcão").strip()
            cliente_contato = (data.get("cliente_contato") or "").strip()
            forma_pagamento = data.get("forma_pagamento", "Dinheiro")
            carrinho = data.get("carrinho", [])
            desconto = float(data.get("desconto", 0.0))
            obs = (data.get("obs") or "").strip()
            
            # Se for fiado / a prazo:
            status_pagamento = data.get("status_pagamento", "Quitado") # 'Quitado' ou 'Em Aberto'
            valor_pago = float(data.get("valor_pago", 0.0))

            if not carrinho:
                conn.close()
                self.send_json({"status": "error", "message": "O carrinho de vendas está vazio."}, status=400)
                return

            subtotal = 0.0
            for item_carrinho in carrinho:
                item_id = item_carrinho["itemId"]
                qtd = int(item_carrinho["quantidade"])
                db_item = c.execute("SELECT * FROM estoque WHERE id=?", (item_id,)).fetchone()
                if not db_item:
                    conn.close()
                    self.send_json({"status": "error", "message": "Peça não encontrada no estoque."}, status=400)
                    return
                if db_item["quantidade"] < qtd:
                    conn.close()
                    self.send_json({
                        "status": "error", 
                        "message": f"Estoque insuficiente para {db_item['marca']} {db_item['modelo']} ({db_item['cor']} - {db_item['tamanho']}). Disponível: {db_item['quantidade']}."
                    }, status=400)
                    return
                preco = float(item_carrinho.get("preco", db_item["venda"]))
                subtotal += (preco * qtd)

            valor_final = max(0.0, subtotal - desconto)
            if status_pagamento == "Quitado":
                valor_pago = valor_final

            venda_id = f"vnd_{int(datetime.now().timestamp()*1000)}"

            # Se cliente_id não foi passado mas digitou nome, verifica se existe cliente cadastrado
            if not cliente_id and cliente_nome != "Cliente Balcão":
                cli_db = c.execute("SELECT id FROM clientes WHERE LOWER(nome)=LOWER(?)", (cliente_nome,)).fetchone()
                if cli_db:
                    cliente_id = cli_db["id"]

            c.execute("""
                INSERT INTO vendas (id, cliente_id, cliente_nome, cliente_contato, forma_pagamento, status_pagamento, subtotal, desconto, valor_final, valor_pago, data_hora, obs)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?)
            """, (venda_id, cliente_id, cliente_nome, cliente_contato, forma_pagamento, status_pagamento, subtotal, desconto, valor_final, valor_pago, obs))

            for idx, item_carrinho in enumerate(carrinho):
                item_id = item_carrinho["itemId"]
                qtd = int(item_carrinho["quantidade"])
                db_item = c.execute("SELECT * FROM estoque WHERE id=?", (item_id,)).fetchone()
                preco = float(item_carrinho.get("preco", db_item["venda"]))
                sub_item = preco * qtd
                iv_id = f"iv_{int(datetime.now().timestamp()*1000)}_{idx}"

                c.execute("""
                    INSERT INTO itens_venda (id, venda_id, item_id, quantidade, preco_unitario, subtotal)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (iv_id, venda_id, item_id, qtd, preco, sub_item))

                c.execute("UPDATE estoque SET quantidade = quantidade - ?, atualizado_em = CURRENT_TIMESTAMP WHERE id = ?", (qtd, item_id))

                mov_id = f"mov_venda_{int(datetime.now().timestamp()*1000)}_{idx}"
                c.execute("""
                    INSERT INTO movimentacoes (id, item_id, tipo, quantidade, data_hora, obs)
                    VALUES (?, ?, 'saida', ?, CURRENT_TIMESTAMP, ?)
                """, (mov_id, item_id, qtd, f"Venda {venda_id} ({cliente_nome}) - Status: {status_pagamento}"))

            conn.commit()
            conn.close()
            self.send_json({"status": "success", "venda_id": venda_id, "valor_final": valor_final})
            return

        # 3. QUITAÇÃO / ABATIMENTO DE FIADO EM ABERTO
        elif path == "/api/vendas/pagar_aberto":
            venda_id = data.get("venda_id")
            valor_pago_agora = float(data.get("valor", 0.0))
            forma_pagto = data.get("forma_pagamento", "Pix")
            obs_pagto = data.get("obs", "")

            venda = c.execute("SELECT * FROM vendas WHERE id=?", (venda_id,)).fetchone()
            if not venda:
                conn.close()
                self.send_json({"status": "error", "message": "Venda não encontrada."}, status=400)
                return

            novo_total_pago = venda["valor_pago"] + valor_pago_agora
            novo_status = "Quitado" if novo_total_pago >= venda["valor_final"] - 0.01 else "Parcial"

            c.execute("""
                UPDATE vendas SET valor_pago=?, status_pagamento=? WHERE id=?
            """, (min(venda["valor_final"], novo_total_pago), novo_status, venda_id))

            pag_id = f"pag_{int(datetime.now().timestamp()*1000)}"
            c.execute("""
                INSERT INTO pagamentos_fiado (id, venda_id, valor, forma_pagamento, data_hora, obs)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, ?)
            """, (pag_id, venda_id, valor_pago_agora, forma_pagto, obs_pagto))

            conn.commit()
            conn.close()
            self.send_json({"status": "success", "novo_status": novo_status, "valor_pago": novo_total_pago})
            return

        elif path == "/api/vendas/cancelar":
            venda_id = data.get("venda_id")
            venda = c.execute("SELECT * FROM vendas WHERE id=?", (venda_id,)).fetchone()
            if not venda:
                conn.close()
                self.send_json({"status": "error", "message": "Venda não encontrada."}, status=400)
                return

            itens = c.execute("SELECT * FROM itens_venda WHERE venda_id=?", (venda_id,)).fetchall()
            for iv in itens:
                c.execute("UPDATE estoque SET quantidade = quantidade + ?, atualizado_em = CURRENT_TIMESTAMP WHERE id = ?", (iv["quantidade"], iv["item_id"]))
                mov_id = f"mov_estorno_{int(datetime.now().timestamp()*1000)}"
                c.execute("""
                    INSERT INTO movimentacoes (id, item_id, tipo, quantidade, data_hora, obs)
                    VALUES (?, ?, 'entrada', ?, CURRENT_TIMESTAMP, ?)
                """, (mov_id, iv["item_id"], iv["quantidade"], f"Estorno Venda {venda_id}"))

            c.execute("DELETE FROM vendas WHERE id=?", (venda_id,))
            conn.commit()
            conn.close()
            self.send_json({"status": "success"})
            return

        elif path == "/api/itens":
            item_id = data.get("id")
            cat = data.get("categoria", "")
            mar = data.get("marca", "")
            mod = data.get("modelo", "")
            cor = data.get("cor", "")
            tam = data.get("tamanho", "M")
            qtd = int(data.get("quantidade", 0))
            custo = float(data.get("custo", 0.0))
            venda = float(data.get("venda", 0.0))

            existente = c.execute(
                "SELECT * FROM estoque WHERE categoria=? AND marca=? AND modelo=? AND cor=? AND tamanho=?",
                (cat, mar, mod, cor, tam)
            ).fetchone()

            if existente:
                novo_id = existente["id"]
                nova_qtd = existente["quantidade"] + qtd
                c.execute(
                    "UPDATE estoque SET quantidade=?, custo=?, venda=?, atualizado_em=CURRENT_TIMESTAMP WHERE id=?",
                    (nova_qtd, custo, venda, novo_id)
                )
            else:
                novo_id = item_id if item_id else f"item_{int(datetime.now().timestamp()*1000)}"
                c.execute("""
                    INSERT INTO estoque (id, categoria, marca, modelo, cor, tamanho, quantidade, custo, venda)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (novo_id, cat, mar, mod, cor, tam, qtd, custo, venda))

            if qtd > 0:
                mov_id = f"mov_{int(datetime.now().timestamp()*1000)}"
                c.execute("""
                    INSERT INTO movimentacoes (id, item_id, tipo, quantidade, data_hora, obs)
                    VALUES (?, ?, 'entrada', ?, CURRENT_TIMESTAMP, 'Cadastro / Atualização de Estoque')
                """, (mov_id, novo_id, qtd))

            conn.commit()
            conn.close()
            self.send_json({"status": "success", "id": novo_id})
            return

        elif path == "/api/itens/atualizar_campo":
            item_id = data.get("id")
            campo = data.get("campo")
            valor = data.get("valor")
            if campo in ["quantidade", "custo", "venda", "tamanho"]:
                c.execute(f"UPDATE estoque SET {campo}=?, atualizado_em=CURRENT_TIMESTAMP WHERE id=?", (valor, item_id))
                conn.commit()
            conn.close()
            self.send_json({"status": "success"})
            return

        elif path == "/api/itens/remover":
            item_id = data.get("id")
            c.execute("DELETE FROM estoque WHERE id=?", (item_id,))
            conn.commit()
            conn.close()
            self.send_json({"status": "success"})
            return

        conn.close()
        self.send_json({"status": "error", "message": "Endpoint não encontrado"}, status=404)

    def send_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

def main():
    init_db()
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    
    print("=" * 60)
    print("  HYPE CLUB - SISTEMA COM MÓDULO DE CLIENTES & FIADO")
    print(f"  -> Porta: {PORT}")
    print(f"  -> Banco: {DB_NAME}")
    print("=" * 60)

    with socketserver.TCPServer(("", PORT), CustomHandler) as httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nServidor finalizado.")

if __name__ == "__main__":
    main()
