class LightweightMapPicker {
  constructor(element, onChange) {
    this.element = element;
    this.tiles = element.querySelector(".map-tiles");
    this.marker = element.querySelector(".map-marker");
    this.onChange = onChange;
    this.center = { latitude: 23.72, longitude: 120.96 };
    this.position = null;
    this.zoom = 7;
    this.pointer = null;
    const [zoomIn, zoomOut] = element.querySelectorAll(".map-controls button");
    zoomIn.addEventListener("click", (event) => { event.stopPropagation(); this.setZoom(this.zoom + 1); });
    zoomOut.addEventListener("click", (event) => { event.stopPropagation(); this.setZoom(this.zoom - 1); });
    element.addEventListener("pointerdown", (event) => this.startPan(event));
    element.addEventListener("pointermove", (event) => this.movePan(event));
    element.addEventListener("pointerup", (event) => this.endPan(event));
    element.addEventListener("pointercancel", () => this.cancelPan());
    this.marker.addEventListener("pointerdown", (event) => this.startMarkerDrag(event));
    window.addEventListener("resize", () => this.resize());
    this.render();
  }

  worldSize() { return 256 * 2 ** this.zoom; }
  project(latitude, longitude) {
    const size = this.worldSize();
    const lat = Math.max(-85.05112878, Math.min(85.05112878, Number(latitude)));
    const sin = Math.sin(lat * Math.PI / 180);
    return {
      x: (Number(longitude) + 180) / 360 * size,
      y: (0.5 - Math.log((1 + sin) / (1 - sin)) / (4 * Math.PI)) * size,
    };
  }

  unproject(x, y) {
    const size = this.worldSize();
    const longitude = x / size * 360 - 180;
    const n = Math.PI - 2 * Math.PI * y / size;
    const latitude = 180 / Math.PI * Math.atan(Math.sinh(n));
    return { latitude, longitude: ((longitude + 540) % 360) - 180 };
  }

  pointToCoordinate(clientX, clientY) {
    const rect = this.element.getBoundingClientRect();
    const center = this.project(this.center.latitude, this.center.longitude);
    return this.unproject(
      center.x + clientX - rect.left - rect.width / 2,
      center.y + clientY - rect.top - rect.height / 2,
    );
  }

  setZoom(value) {
    this.zoom = Math.max(2, Math.min(19, value));
    this.render();
  }

  setPosition(latitude, longitude, center = true) {
    this.position = { latitude: Number(latitude), longitude: Number(longitude) };
    if (center) this.center = { ...this.position };
    if (center && this.zoom < 14) this.zoom = 14;
    this.marker.classList.remove("hidden");
    this.render();
  }

  focus(latitude, longitude) {
    this.center = { latitude: Number(latitude), longitude: Number(longitude) };
    this.zoom = Math.max(this.zoom, 16);
    this.position = null;
    this.marker.classList.add("hidden");
    this.render();
  }

  clearPosition() {
    this.position = null;
    this.marker.classList.add("hidden");
    this.render();
  }

  startPan(event) {
    if (event.target.closest(".map-controls, .map-attribution, .map-marker")) return;
    const center = this.project(this.center.latitude, this.center.longitude);
    this.pointer = { id: event.pointerId, x: event.clientX, y: event.clientY, center, moved: false, marker: false };
    this.element.setPointerCapture(event.pointerId);
    this.element.classList.add("dragging");
  }

  movePan(event) {
    if (!this.pointer || this.pointer.id !== event.pointerId || this.pointer.marker) return;
    const dx = event.clientX - this.pointer.x;
    const dy = event.clientY - this.pointer.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) this.pointer.moved = true;
    if (!this.pointer.moved) return;
    this.center = this.unproject(this.pointer.center.x - dx, this.pointer.center.y - dy);
    this.render();
  }

  endPan(event) {
    if (!this.pointer || this.pointer.id !== event.pointerId || this.pointer.marker) return;
    const moved = this.pointer.moved;
    this.cancelPan();
    if (!moved) {
      const value = this.pointToCoordinate(event.clientX, event.clientY);
      this.setPosition(value.latitude, value.longitude, false);
      this.onChange(value.latitude, value.longitude, "地圖標記");
    }
  }

  cancelPan() {
    this.pointer = null;
    this.element.classList.remove("dragging");
  }

  startMarkerDrag(event) {
    event.preventDefault();
    event.stopPropagation();
    this.pointer = { id: event.pointerId, marker: true };
    this.marker.setPointerCapture(event.pointerId);
    const move = (moveEvent) => {
      if (!this.pointer || moveEvent.pointerId !== this.pointer.id) return;
      const value = this.pointToCoordinate(moveEvent.clientX, moveEvent.clientY);
      this.position = value;
      this.renderMarker();
      this.onChange(value.latitude, value.longitude, "拖曳地圖標記");
    };
    const finish = () => {
      this.pointer = null;
      this.marker.removeEventListener("pointermove", move);
      this.marker.removeEventListener("pointerup", finish);
      this.marker.removeEventListener("pointercancel", finish);
    };
    this.marker.addEventListener("pointermove", move);
    this.marker.addEventListener("pointerup", finish);
    this.marker.addEventListener("pointercancel", finish);
  }

  resize() { this.render(); }

  render() {
    const width = this.element.clientWidth;
    const height = this.element.clientHeight;
    if (!width || !height) return;
    const size = this.worldSize();
    const tileCount = 2 ** this.zoom;
    const center = this.project(this.center.latitude, this.center.longitude);
    const left = center.x - width / 2;
    const top = center.y - height / 2;
    const minX = Math.floor(left / 256);
    const maxX = Math.floor((left + width) / 256);
    const minY = Math.max(0, Math.floor(top / 256));
    const maxY = Math.min(tileCount - 1, Math.floor((top + height) / 256));
    const fragment = document.createDocumentFragment();
    for (let y = minY; y <= maxY; y += 1) {
      for (let x = minX; x <= maxX; x += 1) {
        const wrappedX = ((x % tileCount) + tileCount) % tileCount;
        const image = document.createElement("img");
        image.className = "map-tile";
        image.alt = "";
        image.draggable = false;
        image.src = `https://tile.openstreetmap.org/${this.zoom}/${wrappedX}/${y}.png`;
        image.style.left = `${x * 256 - left}px`;
        image.style.top = `${y * 256 - top}px`;
        fragment.appendChild(image);
      }
    }
    this.tiles.replaceChildren(fragment);
    this.renderMarker(center, size);
  }

  renderMarker(center = this.project(this.center.latitude, this.center.longitude), size = this.worldSize()) {
    if (!this.position) return;
    const width = this.element.clientWidth;
    const height = this.element.clientHeight;
    const point = this.project(this.position.latitude, this.position.longitude);
    let dx = point.x - center.x;
    if (dx > size / 2) dx -= size;
    if (dx < -size / 2) dx += size;
    this.marker.style.left = `${width / 2 + dx}px`;
    this.marker.style.top = `${height / 2 + point.y - center.y}px`;
  }
}
