import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from sqlalchemy import String, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

DATABASE_URL = "sqlite:///weather.db"
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
MIN_UPDATE_INTERVAL = timedelta(minutes=1)

# Начальные данные: попадают в БД только при первом запуске, когда таблица пустая
SEED_CITIES = {
    "Minsk": (53.90, 27.56),
    "Guangzhou": (22.87, 113.45),
    "Tokyo": (35.6762, 139.6503),
    "New York": (40.7128, -74.0060),
    "Paris": (48.8566, 2.3522),
    "Moscow": (55.7558, 37.6176),
    "Rome": (41.9028, 12.4964),
    "Madrid": (40.4168, -3.7038),
    "Toronto": (43.6532, -79.3832),
    "Sydney": (-33.8688, 151.2093),
    "Los Angeles": (34.0522, -118.2437),
    "Chicago": (41.8781, -87.6298),
    "Dubai": (25.2048, 55.2708),
    "Singapore": (1.3521, 103.8198),
    "Hong Kong": (22.3193, 114.1694),
}
SEED_ACTIVE = {"Minsk", "Guangzhou", "Paris"}


# ---------- База данных ----------

# check_same_thread=False: FastAPI может открыть и закрыть сессию в разных потоках
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})


class Base(DeclarativeBase):
    pass


class City(Base):
    __tablename__ = "cities"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    latitude: Mapped[float]
    longitude: Mapped[float]
    is_active: Mapped[bool] = mapped_column(default=False)
    temperature: Mapped[float | None]
    updated_at: Mapped[datetime | None]  # UTC


def get_db():
    with Session(engine) as session:
        yield session


def utcnow() -> datetime:
    # SQLite не хранит часовой пояс, поэтому храним "наивное" время в UTC
    return datetime.now(timezone.utc).replace(tzinfo=None)


def seed(session: Session) -> None:
    if session.scalar(select(City).limit(1)) is not None:
        return
    session.add_all(
        City(name=name, latitude=lat, longitude=lon, is_active=name in SEED_ACTIVE)
        for name, (lat, lon) in SEED_CITIES.items()
    )
    session.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        seed(session)
    yield


# ---------- Приложение и шаблоны ----------

app = FastAPI(title="City Weather", lifespan=lifespan)
templates = Jinja2Templates(directory="templates")


def ago(dt: datetime | None) -> str:
    if dt is None:
        return "never"
    seconds = int((utcnow() - dt).total_seconds())
    if seconds < 60:
        return f"{seconds} s ago"
    if seconds < 3600:
        return f"{seconds // 60} min ago"
    return f"{seconds // 3600} h ago"


templates.env.filters["ago"] = ago


# ---------- Погода ----------

def needs_update(city: City, now: datetime) -> bool:
    return city.updated_at is None or now - city.updated_at >= MIN_UPDATE_INTERVAL


async def fetch_temperature(client: httpx.AsyncClient, city: City, sem: asyncio.Semaphore) -> float | None:
    async with sem:
        print(f"Fetching temp for {city.name}")
        try:
            resp = await client.get(
                OPEN_METEO_URL,
                params={"latitude": city.latitude, "longitude": city.longitude, "current": "temperature_2m"},
            )
            resp.raise_for_status()
        except httpx.HTTPError as e:
            # Ошибка по одному городу не должна ломать обновление остальных
            print(f"Failed to fetch {city.name}: {e}")
            return None
    return resp.json()["current"]["temperature_2m"]


async def update_temperatures(session: Session, cities: list[City]) -> None:
    stale = [city for city in cities if needs_update(city, utcnow())]
    if not stale:
        return

    semaphore = asyncio.Semaphore(3)
    async with httpx.AsyncClient(timeout=10) as client:
        async with asyncio.TaskGroup() as group:
            tasks = {city: group.create_task(fetch_temperature(client, city, semaphore)) for city in stale}

    now = utcnow()
    for city, task in tasks.items():
        temperature = task.result()
        if temperature is not None:
            city.temperature = temperature
            city.updated_at = now
    session.commit()


def get_city_or_404(session: Session, city_id: int) -> City:
    city = session.get(City, city_id)
    if city is None:
        raise HTTPException(status_code=404, detail="City not found")
    return city


# ---------- Маршруты ----------

@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request, session: Session = Depends(get_db)):
    cities = session.scalars(select(City).order_by(City.name)).all()
    return templates.TemplateResponse(
        name="index.html",
        request=request,
        context={
            "active_cities": [c for c in cities if c.is_active],
            "inactive_cities": [c for c in cities if not c.is_active],
        },
    )


@app.post("/refresh")
async def refresh(session: Session = Depends(get_db)):
    active = session.scalars(select(City).where(City.is_active)).all()
    await update_temperatures(session, list(active))
    return RedirectResponse("/", status_code=303)


@app.post("/cities/{city_id}/activate")
async def activate_city(city_id: int, session: Session = Depends(get_db)):
    city = get_city_or_404(session, city_id)
    city.is_active = True
    session.commit()
    await update_temperatures(session, [city])
    return RedirectResponse("/", status_code=303)


@app.post("/cities/{city_id}/deactivate")
async def deactivate_city(city_id: int, session: Session = Depends(get_db)):
    city = get_city_or_404(session, city_id)
    city.is_active = False
    session.commit()
    return RedirectResponse("/", status_code=303)
