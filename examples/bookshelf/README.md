# Bookshelf

A small Flask API used as the factory's second sample service. It differs from the first test service
on purpose: Flask instead of FastAPI, gunicorn instead of uvicorn, SQLite/SQLAlchemy, an outbound HTTP
dependency (a pricing API), plain Kubernetes manifests instead of Helm, and the app at the repo root.

It has no observability. Run the factory on it with:

    opfactory onboard services/bookshelf
