// SINBHA 3D Centered Connectivity Mesh Globe (Three.js WebGL — clean rotating globe + scroll parallax)
(function () {
  const canvas = document.getElementById('bg3d');
  if (!canvas) return;

  const state = {
    mouseX: 0,
    mouseY: 0,
    targetX: 0,
    targetY: 0,
    scrollY: 0,
    targetScrollY: 0,
    page: 'home',
  };

  window.addEventListener('mousemove', (e) => {
    state.targetX = (e.clientX / window.innerWidth) * 2 - 1;
    state.targetY = -(e.clientY / window.innerHeight) * 2 + 1;
  }, { passive: true });

  window.addEventListener('scroll', () => {
    state.targetScrollY = window.scrollY || window.pageYOffset || 0;
  }, { passive: true });

  window.setSinbha3DPage = function (pageName) {
    state.page = pageName;
  };

  function initFallback2D() {
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    let w = 0, h = 0;
    const nodes = Array.from({ length: 28 }, (_, i) => ({
      x: 0.1 + Math.random() * 0.8,
      y: 0.1 + Math.random() * 0.8,
      vx: (Math.random() - 0.5) * 0.00022,
      vy: (Math.random() - 0.5) * 0.00022,
      r: 2.5 + (i % 4),
    }));
    function resize() {
      w = canvas.width = window.innerWidth;
      h = canvas.height = window.innerHeight;
    }
    resize();
    window.addEventListener('resize', resize);
    function draw() {
      ctx.clearRect(0, 0, w, h);
      for (let i = 0; i < nodes.length; i++) {
        const a = nodes[i];
        a.x += a.vx; a.y += a.vy;
        if (a.x < 0.05 || a.x > 0.95) a.vx *= -1;
        if (a.y < 0.05 || a.y > 0.95) a.vy *= -1;
        for (let j = i + 1; j < nodes.length; j++) {
          const b = nodes[j];
          const dx = (a.x - b.x) * w;
          const dy = (a.y - b.y) * h;
          const dist = Math.hypot(dx, dy);
          if (dist < 180) {
            ctx.strokeStyle = `rgba(242,95,133,${(1 - dist / 180) * 0.14})`;
            ctx.lineWidth = 1;
            ctx.beginPath();
            ctx.moveTo(a.x * w, a.y * h);
            ctx.lineTo(b.x * w, b.y * h);
            ctx.stroke();
          }
        }
        ctx.fillStyle = 'rgba(242,95,133,0.32)';
        ctx.beginPath();
        ctx.arc(a.x * w, a.y * h, a.r, 0, Math.PI * 2);
        ctx.fill();
      }
      requestAnimationFrame(draw);
    }
    draw();
  }

  function initThree(THREE) {
    let renderer;
    try {
      renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true, powerPreference: 'high-performance' });
    } catch (_) {
      initFallback2D();
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(window.innerWidth, window.innerHeight);

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(46, window.innerWidth / window.innerHeight, 0.1, 100);
    camera.position.set(0, 0.25, 10.6);

    // Warm rose-gold studio lighting
    scene.add(new THREE.AmbientLight(0xfff6f9, 1.0));
    const keyLight = new THREE.DirectionalLight(0xffd2df, 1.25);
    keyLight.position.set(6, 9, 6);
    scene.add(keyLight);
    const rimLight = new THREE.PointLight(0xf25f85, 1.5, 28);
    rimLight.position.set(-5, 1, 6);
    scene.add(rimLight);
    const peachLight = new THREE.PointLight(0xffe6cc, 1.1, 24);
    peachLight.position.set(5, -4, 4);
    scene.add(peachLight);

    // ---- 1. CENTERED Multi-Device AI Globe Hub ----
    const hub = new THREE.Group();
    hub.position.set(0.0, 0.15, -2.5);
    scene.add(hub);

    // Translucent soft rose-quartz AI Brain core
    const core = new THREE.Mesh(
      new THREE.SphereGeometry(0.95, 40, 40),
      new THREE.MeshPhysicalMaterial({
        color: 0xffb3c9,
        emissive: 0xffd6e2,
        emissiveIntensity: 0.22,
        roughness: 0.18,
        metalness: 0.05,
        clearcoat: 0.9,
        clearcoatRoughness: 0.12,
        transparent: true,
        opacity: 0.36,
      })
    );
    hub.add(core);

    // Delicate globe wireframe shell (clearly reads as a connected globe!)
    const globeShell = new THREE.Mesh(
      new THREE.SphereGeometry(2.05, 24, 18),
      new THREE.MeshBasicMaterial({
        color: 0xf47a9e,
        wireframe: true,
        transparent: true,
        opacity: 0.095,
      })
    );
    hub.add(globeShell);

    // Inner geodesic neural lattice
    const neuralShell = new THREE.Mesh(
      new THREE.IcosahedronGeometry(1.32, 1),
      new THREE.MeshBasicMaterial({ color: 0xf25f85, wireframe: true, transparent: true, opacity: 0.14 })
    );
    hub.add(neuralShell);

    // Luminous meridian & orbital frosted-glass tracks
    const orbitSpecs = [
      { r: 2.35, rx: Math.PI * 0.42, ry: 0.12, color: 0xffb8cc, op: 0.38 },
      { r: 2.85, rx: -Math.PI * 0.24, ry: Math.PI * 0.28, color: 0xf67aa0, op: 0.30 },
      { r: 3.30, rx: Math.PI * 0.16, ry: -Math.PI * 0.32, color: 0xffd2e0, op: 0.34 },
      { r: 2.05, rx: 0.0, ry: Math.PI * 0.5, color: 0xf25f85, op: 0.18 },
    ];
    const orbits = orbitSpecs.map((sp) => {
      const m = new THREE.Mesh(
        new THREE.TorusGeometry(sp.r, 0.018, 12, 108),
        new THREE.MeshStandardMaterial({
          color: sp.color,
          emissive: sp.color,
          emissiveIntensity: 0.22,
          roughness: 0.42,
          metalness: 0.06,
          transparent: true,
          opacity: sp.op,
        })
      );
      m.rotation.set(sp.rx, sp.ry, 0);
      hub.add(m);
      return m;
    });

    // ---- 2. Pure Globe Connectivity Nodes & Signal Pulses (zero device meshes) ----
    const signalNodes = [];
    const nodeCoords = [
      { lat: 0.48, lon: 0.3, r: 2.06 },
      { lat: -0.36, lon: 1.45, r: 2.06 },
      { lat: 0.72, lon: 2.6, r: 2.06 },
      { lat: -0.58, lon: 3.85, r: 2.06 },
      { lat: 0.18, lon: 4.9, r: 2.06 },
      { lat: -0.15, lon: 5.75, r: 2.06 },
      { lat: 1.05, lon: 0.95, r: 2.06 },
      { lat: -0.95, lon: 2.25, r: 2.06 },
    ];
    const nodeGeo = new THREE.SphereGeometry(0.085, 16, 16);
    const haloGeo = new THREE.SphereGeometry(0.15, 14, 14);
    for (let i = 0; i < nodeCoords.length; i++) {
      const c = nodeCoords[i];
      const pos = new THREE.Vector3(
        c.r * Math.cos(c.lat) * Math.cos(c.lon),
        c.r * Math.sin(c.lat),
        c.r * Math.cos(c.lat) * Math.sin(c.lon)
      );
      const dot = new THREE.Mesh(
        nodeGeo,
        new THREE.MeshBasicMaterial({ color: i % 2 === 0 ? 0xf25f85 : 0xff9ebb, transparent: true, opacity: 0.9 })
      );
      dot.position.copy(pos);
      const halo = new THREE.Mesh(
        haloGeo,
        new THREE.MeshBasicMaterial({ color: 0xf47295, transparent: true, opacity: 0.25 })
      );
      halo.position.copy(pos);
      const coreRay = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(0, 0, 0), pos.clone()]),
        new THREE.LineBasicMaterial({ color: 0xf25f85, transparent: true, opacity: 0.18 })
      );
      hub.add(dot, halo, coreRay);
      signalNodes.push({ pos, dot, halo, phase: i * 0.85 });
    }

    // Curved connectivity beams linking points across the globe
    const arcPairs = [
      [0, 1], [1, 2], [2, 3], [3, 4], [4, 5], [5, 0], [6, 2], [7, 4], [0, 3], [1, 5]
    ];
    const arcBeams = arcPairs.map(([iA, iB], idx) => {
      const a = signalNodes[iA].pos;
      const b = signalNodes[iB].pos;
      const mid = a.clone().add(b).multiplyScalar(0.5).normalize().multiplyScalar(2.65);
      const curve = new THREE.QuadraticBezierCurve3(a, mid, b);
      const pts = curve.getPoints(28);
      const line = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints(pts),
        new THREE.LineBasicMaterial({ color: 0xf47295, transparent: true, opacity: 0.3 })
      );
      const pulse = new THREE.Mesh(
        new THREE.SphereGeometry(0.055, 12, 12),
        new THREE.MeshBasicMaterial({ color: 0xe84876, transparent: true, opacity: 0.9 })
      );
      hub.add(line, pulse);
      return { curve, pulse, offset: idx * 0.14 };
    });

    // ---- 3. Calm Ambient Background Constellation (zero falling confetti!) ----
    const bgNodeCount = 30;
    const bgNodes = [];
    const bgGroup = new THREE.Group();
    scene.add(bgGroup);

    const dotGeo = new THREE.SphereGeometry(0.05, 10, 10);
    for (let i = 0; i < bgNodeCount; i++) {
      const m = new THREE.Mesh(
        dotGeo,
        new THREE.MeshBasicMaterial({
          color: i % 3 === 0 ? 0xf25f85 : 0xf9a8c0,
          transparent: true,
          opacity: 0.18 + Math.random() * 0.16,
        })
      );
      m.position.set(
        (Math.random() - 0.5) * 20,
        (Math.random() - 0.5) * 11,
        -5 - Math.random() * 6
      );
      m.userData = {
        bx: m.position.x,
        by: m.position.y,
        phase: Math.random() * Math.PI * 2,
        amp: 0.16 + Math.random() * 0.22,
      };
      bgGroup.add(m);
      bgNodes.push(m);
    }

    const linkPairs = [];
    for (let i = 0; i < bgNodes.length; i++) {
      for (let j = i + 1; j < bgNodes.length; j++) {
        if (bgNodes[i].position.distanceTo(bgNodes[j].position) < 3.7 && linkPairs.length < 34) {
          const geo = new THREE.BufferGeometry().setFromPoints([
            bgNodes[i].position.clone(),
            bgNodes[j].position.clone(),
          ]);
          const line = new THREE.Line(
            geo,
            new THREE.LineBasicMaterial({ color: 0xf25f85, transparent: true, opacity: 0.065 })
          );
          bgGroup.add(line);
          linkPairs.push({ a: bgNodes[i], b: bgNodes[j], line });
        }
      }
    }

    // Center the globe heroically across pages (slightly softer depth on dense forms)
    const pageTargets = {
      home:       { x: 0.0,  y: 0.2,  z: -2.4, s: 1.06 },
      downloads:  { x: 0.0,  y: 0.1,  z: -3.6, s: 0.88 },
      playground: { x: 0.0,  y: 0.35, z: -5.0, s: 0.72 },
      updates:    { x: 0.0,  y: 0.0,  z: -3.8, s: 0.82 },
      setup:      { x: 0.0,  y: 0.05, z: -3.6, s: 0.85 },
    };

    window.addEventListener('resize', () => {
      camera.aspect = window.innerWidth / window.innerHeight;
      camera.updateProjectionMatrix();
      renderer.setSize(window.innerWidth, window.innerHeight);
    });

    const clock = new THREE.Clock();
    function animate() {
      const t = clock.getElapsedTime();
      state.mouseX += (state.targetX - state.mouseX) * 0.05;
      state.mouseY += (state.targetY - state.mouseY) * 0.05;
      state.scrollY += (state.targetScrollY - state.scrollY) * 0.08;
      const scrollNorm = Math.min(state.scrollY / 900, 1.6);

      const tgt = pageTargets[state.page] || pageTargets.home;
      hub.position.x += (tgt.x - hub.position.x) * 0.04;
      hub.position.y += (tgt.y + Math.sin(t * 0.65) * 0.1 - scrollNorm * 0.35 - hub.position.y) * 0.04;
      hub.position.z += (tgt.z - scrollNorm * 0.6 - hub.position.z) * 0.04;
      const curS = hub.scale.x + (tgt.s - hub.scale.x) * 0.04;
      hub.scale.setScalar(curS);

      hub.rotation.y = t * 0.16 + state.mouseX * 0.32 + scrollNorm * 0.85;
      hub.rotation.x = state.mouseY * 0.16 + scrollNorm * 0.18;

      const breathe = 1 + Math.sin(t * 1.3) * 0.04;
      core.scale.setScalar(breathe);
      globeShell.rotation.y = t * 0.18;
      neuralShell.rotation.y = -t * 0.2;
      neuralShell.rotation.x = t * 0.09;

      orbits[0].rotation.z = t * 0.26;
      orbits[1].rotation.z = -t * 0.2;
      orbits[2].rotation.z = t * 0.15;
      orbits[3].rotation.y = Math.PI * 0.5 + t * 0.18;

      // Pulse connectivity nodes and stream signal packets along globe arcs
      for (const n of signalNodes) {
        const pulseScale = 1 + 0.35 * Math.sin(t * 2.4 + n.phase);
        n.halo.scale.setScalar(pulseScale);
      }
      for (const b of arcBeams) {
        const u = (t * 0.45 + b.offset) % 1.0;
        b.pulse.position.copy(b.curve.getPoint(u));
      }

      // Calm breathing background constellation
      for (const n of bgNodes) {
        n.position.x = n.userData.bx + Math.sin(t * 0.32 + n.userData.phase) * n.userData.amp;
        n.position.y = n.userData.by + Math.cos(t * 0.28 + n.userData.phase) * n.userData.amp;
      }
      for (const pair of linkPairs) {
        const arr = pair.line.geometry.attributes.position.array;
        arr[0] = pair.a.position.x; arr[1] = pair.a.position.y; arr[2] = pair.a.position.z;
        arr[3] = pair.b.position.x; arr[4] = pair.b.position.y; arr[5] = pair.b.position.z;
        pair.line.geometry.attributes.position.needsUpdate = true;
      }

      camera.position.x = state.mouseX * 0.35;
      camera.position.y = 0.25 + state.mouseY * 0.22;
      camera.lookAt(0, 0, 0);

      renderer.render(scene, camera);
      requestAnimationFrame(animate);
    }
    animate();
  }

  import('https://cdn.jsdelivr.net/npm/three@0.170.0/build/three.module.js')
    .then(initThree)
    .catch(() => initFallback2D());
})();
