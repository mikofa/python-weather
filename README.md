# python-weather

Small weather app: FastAPI + SQLAlchemy + Jinja2, temperatures from
[Open-Meteo](https://open-meteo.com/).

Cities are stored in SQLite. The page shows active cities with their
temperature and lets you enable or disable the others. Temperatures are
refreshed from the API at most once per minute.

## Run

```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --reload
```

Then open http://127.0.0.1:8000/.

On the first start the app creates `weather.db` and fills it with 15 cities
(Minsk, Guangzhou and Paris are active by default). Delete the file to reset
the database.
