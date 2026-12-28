"""Writes tasks.jsonl: everyday questions about the shop, each with the answer that its own query gives.

usage: make_tasks.py DATABASE COUNT [SEED]
"""
import itertools
import json
import random
import sqlite3
import sys

db = sqlite3.connect(sys.argv[1])
pick = random.Random(int(sys.argv[3]) if len(sys.argv) > 3 else 0)


def one(sql, *values):
    return db.execute(sql, values).fetchone()


def some(sql):
    return pick.choice(db.execute(sql).fetchall())


def customer_total():
    first, last = some("SELECT FirstName, LastName FROM Customer")
    return f"How much money has the customer {first} {last} spent in total?", one(
        "SELECT ROUND(SUM(Total), 2) FROM Invoice JOIN Customer USING (CustomerId) WHERE FirstName = ? AND LastName = ?", first, last)[0]


def country_customers():
    country, = some("SELECT DISTINCT Country FROM Customer")
    return f"How many customers live in {country}?", one("SELECT COUNT(*) FROM Customer WHERE Country = ?", country)[0]


def artist_albums():
    name, = some("SELECT Name FROM Artist JOIN Album USING (ArtistId) GROUP BY ArtistId HAVING COUNT(*) > 1")
    return f"How many albums does the shop have by {name}?", one("SELECT COUNT(*) FROM Album JOIN Artist USING (ArtistId) WHERE Name = ?", name)[0]


def genre_tracks():
    name, = some("SELECT Name FROM Genre")
    return f"How many tracks are in the genre {name}?", one("SELECT COUNT(*) FROM Track JOIN Genre USING (GenreId) WHERE Genre.Name = ?", name)[0]


def country_sales():
    country, = some("SELECT DISTINCT BillingCountry FROM Invoice")
    return f"What is the total value of all invoices billed to {country}?", one("SELECT ROUND(SUM(Total), 2) FROM Invoice WHERE BillingCountry = ?", country)[0]


def rep_customers():
    first, last = some("SELECT DISTINCT e.FirstName, e.LastName FROM Employee e JOIN Customer c ON c.SupportRepId = e.EmployeeId")
    return f"How many customers does the employee {first} {last} look after?", one(
        "SELECT COUNT(*) FROM Customer c JOIN Employee e ON c.SupportRepId = e.EmployeeId WHERE e.FirstName = ? AND e.LastName = ?", first, last)[0]


def album_artist():
    title, name = some("SELECT Title, Name FROM Album JOIN Artist USING (ArtistId) GROUP BY Title HAVING COUNT(*) = 1")
    return f'Which artist made the album "{title}"?', name


def year_invoices():
    year, count = some("SELECT strftime('%Y', InvoiceDate), COUNT(*) FROM Invoice GROUP BY 1")
    return f"How many invoices were issued in {year}?", count


kinds = [customer_total, country_customers, artist_albums, genre_tracks, country_sales, rep_customers, album_artist, year_invoices]
seen: set = set()
for turn in itertools.count():
    if len(seen) == int(sys.argv[2]):
        break
    question, answer = kinds[turn % len(kinds)]()
    if question not in seen and answer != 1:  # a wrong query gives 1 too easily, as when it counts the genre and not its tracks
        seen.add(question)
        print(json.dumps({"question": question, "answer": answer}, ensure_ascii=False))
