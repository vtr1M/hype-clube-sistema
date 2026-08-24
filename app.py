# -*- coding: utf-8 -*-
"""
Sistema Hype Club - Online & Protegido por Senha
Compatível com Render, Railway, Fly.io e PythonAnywhere (Nível Gratuito).
"""

import http.server
import socketserver
import sqlite3
import json
import os
import urllib.parse
from datetime import datetime
import hashlib
import secrets

PORT = int(os.environ.get("PORT", 8080))
DB_NAME = os.environ.get("DB_PATH", "hype_club.db")
# Senha padrão de acesso (pode ser alterada via variável de ambiente no servidor)
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "hype123")

# Armazena tokens de sessão válidos em memória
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

    c.execute("""
    CREATE TABLE IF NOT EXISTS vendas (
        id TEXT PRIMARY KEY,
        cliente_nome TEXT NOT NULL DEFAULT 'Cliente Balcão',
        cliente_contato TEXT,
        forma_pagamento TEXT NOT NULL,
        subtotal REAL NOT NULL,
        desconto REAL NOT NULL DEFAULT 0.0,
        valor_final REAL NOT NULL,
        data_hora DATETIME DEFAULT CURRENT_TIMESTAMP,
        obs TEXT
    );
    """)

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

        # Endpoints protegidos
        if path.startswith("/api/"):
            if not self.is_authenticated():
                self.send_json({"status": "unauthorized", "message": "Autenticação necessária."}, status=401)
                return

            if path == "/api/itens":
                conn = get_db()
                items = conn.execute("SELECT * FROM estoque ORDER BY categoria, marca, modelo, cor, tamanho").fetchall()
                conn.close()
                self.send_json(items)
                return

            elif path == "/api/movimentacoes":
                conn = get_db()
                movs = conn.execute("SELECT * FROM movimentacoes ORDER BY data_hora DESC LIMIT 100").fetchall()
                conn.close()
                self.send_json(movs)
                return

            elif path == "/api/vendas":
                conn = get_db()
                vendas = conn.execute("SELECT * FROM vendas ORDER BY data_hora DESC").fetchall()
                for v in vendas:
                    itens = conn.execute("""
                        SELECT iv.*, e.categoria, e.marca, e.modelo, e.cor, e.tamanho 
                        FROM itens_venda iv
                        LEFT JOIN estoque e ON iv.item_id = e.id
                        WHERE iv.venda_id = ?
                    """, (v["id"],)).fetchall()
                    v["itens"] = itens
                conn.close()
                self.send_json(vendas)
                return

            elif path == "/api/backup":
                conn = get_db()
                items = conn.execute("SELECT * FROM estoque").fetchall()
                vendas = conn.execute("SELECT * FROM vendas").fetchall()
                itens_v = conn.execute("SELECT * FROM itens_venda").fetchall()
                movs = conn.execute("SELECT * FROM movimentacoes").fetchall()
                conn.close()
                backup = {
                    "data": datetime.now().isoformat(),
                    "itens": items,
                    "vendas": vendas,
                    "itens_venda": itens_v,
                    "movimentacoes": movs
                }
                self.send_json(backup)
                return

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

        # Login público
        if path == "/api/login":
            senha_digitada = data.get("password", "")
            if senha_digitada == ADMIN_PASSWORD:
                token = secrets.token_hex(24)
                ACTIVE_SESSIONS.add(token)
                self.send_json({"status": "success", "token": token})
            else:
                self.send_json({"status": "error", "message": "Senha incorreta."}, status=401)
            return

        # Valida autenticação para todas as demais ações da API
        if not self.is_authenticated():
            self.send_json({"status": "unauthorized", "message": "Acesso não autorizado."}, status=401)
            return

        conn = get_db()
        c = conn.cursor()

        if path == "/api/vendas":
            cliente_nome = (data.get("cliente_nome") or "Cliente Balcão").strip()
            cliente_contato = (data.get("cliente_contato") or "").strip()
            forma_pagamento = data.get("forma_pagamento", "Dinheiro")
            carrinho = data.get("carrinho", [])
            desconto = float(data.get("desconto", 0.0))
            obs = (data.get("obs") or "").strip()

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
            venda_id = f"vnd_{int(datetime.now().timestamp()*1000)}"

            c.execute("""
                INSERT INTO vendas (id, cliente_nome, cliente_contato, forma_pagamento, subtotal, desconto, valor_final, data_hora, obs)
                VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, ?)
            """, (venda_id, cliente_nome, cliente_contato, forma_pagamento, subtotal, desconto, valor_final, obs))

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
                """, (mov_id, item_id, qtd, f"Venda {venda_id} para {cliente_nome} ({forma_pagamento})"))

            conn.commit()
            conn.close()
            self.send_json({"status": "success", "venda_id": venda_id, "valor_final": valor_final})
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
                """, (mov_id, iv["item_id"], iv["quantidade"], f"Estorno / Cancelamento de Venda {venda_id}"))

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

        elif path == "/api/itens/importar":
            novos = data.get("itens", [])
            count = 0
            for item in novos:
                existente = c.execute(
                    "SELECT id FROM estoque WHERE categoria=? AND marca=? AND modelo=? AND cor=? AND tamanho=?",
                    (item['categoria'], item['marca'], item['modelo'], item['cor'], item['tamanho'])
                ).fetchone()
                if not existente:
                    novo_id = f"item_{int(datetime.now().timestamp()*1000)}_{count}"
                    c.execute("""
                        INSERT INTO estoque (id, categoria, marca, modelo, cor, tamanho, quantidade, custo, venda)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (novo_id, item['categoria'], item['marca'], item['modelo'], item['cor'], item['tamanho'], 0, 0.0, 0.0))
                    count += 1
            conn.commit()
            conn.close()
            self.send_json({"status": "success", "importados": count})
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
    print("  HYPE CLUB - SISTEMA DE ESTOQUE E PDV ONLINE")
    print(f"  -> Porta: {PORT}")
    print(f"  -> Senha de Acesso: {ADMIN_PASSWORD}")
    print("=" * 60)

    with socketserver.TCPServer(("", PORT), CustomHandler) as httpd:
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nServidor finalizado.")

if __name__ == "__main__":
    main()
