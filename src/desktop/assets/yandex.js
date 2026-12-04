window.mapState = "idle";
let map;
let markers = [];

window.startMap = async function (key) {
    if (window.mapState !== "idle") return;
    window.mapState = "loading";
    const status = document.getElementById("map-status");
    const script = document.createElement("script");
    const url = new URL("https://api-maps.yandex.ru/v3/");
    url.searchParams.set("apikey", key);
    url.searchParams.set("lang", "ru_RU");
    const loadApi = new Promise((resolve, reject) => {
        script.addEventListener("load", resolve, {once: true});
        script.addEventListener("error", reject, {once: true});
        script.src = url.toString();
        document.head.append(script);
    });
    let timer;
    try {
        const timeout = new Promise((_, reject) => {
            timer = setTimeout(() => reject(new Error("Карта недоступна")), 12000);
        });
        await Promise.race([loadApi.then(() => ymaps3.ready), timeout]);
        const {YMap, YMapDefaultSchemeLayer, YMapDefaultFeaturesLayer} = ymaps3;
        map = new YMap(document.getElementById("map"), {
            location: {center: [20.5073, 54.7105], zoom: 13}
        });
        map.addChild(new YMapDefaultSchemeLayer());
        map.addChild(new YMapDefaultFeaturesLayer());
        status.hidden = true;
        window.mapState = "ready";
    } catch {
        window.mapState = "error";
        status.textContent = "Проверьте интернет, ключ и HTTP Referer.";
    } finally {
        clearTimeout(timer);
    }
};

window.updateMarkers = function (points) {
    if (!map) return;
    markers.forEach(marker => map.removeChild(marker));
    markers = points.map(point => {
        const isIncident = point.kind === "incident";
        const element = document.createElement(isIncident ? "button" : "span");
        element.className = "marker";
        element.textContent = point.label;
        if (isIncident) {
            element.type = "button";
            element.classList.add("marker--incident");
            if (point.status === "pending") element.classList.add("marker--pending");
            element.addEventListener("click", event => {
                event.stopPropagation();
                window.location.assign("/select?id=" + encodeURIComponent(point.id));
            });
        }
        const marker = new ymaps3.YMapMarker({coordinates: point.coordinates, zIndex: isIncident ? 2 : 1}, element);
        map.addChild(marker);
        return marker;
    });
};
