"""Bookshelf: a small sample service with no observability, used to prove the factory is generic."""
from __future__ import annotations

import os

import requests
from flask import Flask, abort, jsonify, request
from sqlalchemy import Column, Integer, String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Session

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:////tmp/bookshelf.db")
PRICING_URL = os.getenv("PRICING_URL", "https://pricing.bookshelf-demo.net")

engine = create_engine(DATABASE_URL)
app = Flask(__name__)


class Base(DeclarativeBase):
    pass


class Book(Base):
    __tablename__ = "books"
    id = Column(Integer, primary_key=True)
    title = Column(String, nullable=False)
    author = Column(String, nullable=False)


Base.metadata.create_all(engine)


@app.get("/healthz")
def healthz():
    return {"status": "ok"}


@app.get("/books")
def list_books():
    with Session(engine) as s:
        return jsonify([{"id": b.id, "title": b.title, "author": b.author} for b in s.scalars(select(Book))])


@app.get("/books/<int:book_id>")
def get_book(book_id: int):
    with Session(engine) as s:
        book = s.get(Book, book_id)
        if book is None:
            abort(404)
        return {"id": book.id, "title": book.title, "author": book.author}


@app.route("/books", methods=["POST"])
def add_book():
    body = request.get_json(force=True)
    with Session(engine) as s:
        book = Book(title=body["title"], author=body["author"])
        s.add(book)
        s.commit()
        return {"id": book.id}, 201


@app.post("/orders")
def place_order():
    body = request.get_json(force=True)
    quote = requests.get(f"{PRICING_URL}/quote", params={"book_id": body["book_id"]}, timeout=5)
    quote.raise_for_status()
    return {"book_id": body["book_id"], "price": quote.json()["price"]}, 201
