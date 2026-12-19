// SINBHA 3D Centered Multi-Device Mesh Globe (Three.js WebGL — zero falling paper confetti!)
// Centered living AI globe showing Phone <-> Laptop <-> Tablet <-> Watch <-> Browser <-> Vault operating together
(function () {
  const canvas = document.getElementById('bg3d');
  if (!canvas) return;

  const state = {
    mouseX: 0,
    mouseY: 0,
    targetX: 0,
    targetY: 0,
    page: 'home',
  };

  window.addEventListener('mousemove', (e) => {
    state.targetX = (e.clientX / window.innerWidth) * 2 - 1;
    state.targetY = -(e.clientY / window.innerHeight) * 2 + 1;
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
      { r: 2.95, rx: -Math.PI * 0.24, ry: Math.PI * 0.28, color: 0xf67aa0, op: 0.28 },
      { r: 3.45, rx: Math.PI * 0.16, ry: -Math.PI * 0.32, color: 0xffd2e0, op: 0.34 },
      { r: 2.05, rx: 0.0, ry: Math.PI * 0.5, color: 0xf25f85, op: 0.16 },
    ];
    const orbits = orbitSpecs.map((sp) => {
      const m = new THREE.Mesh(
        new THREE.TorusGeometry(sp.r, 0.018, 12, 108),
        new THREE.MeshStandardMaterial({
          color: sp.color,
          emissive: sp.color,
          emissiveIntensity: 0.2,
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

    // Helper: create recognizable pastel-metallic device material
    const bodyMat = (hex) => new THREE.MeshPhysicalMaterial({
      color: hex,
      emissive: 0xffe4ec,
      emissiveIntensity: 0.12,
      roughness: 0.28,
      metalness: 0.1,
      clearcoat: 0.7,
    });
    const screenMat = (hex = 0xfff5f8) => new THREE.MeshBasicMaterial({ color: hex, transparent: true, opacity: 0.92 });

    // Orbiting 3D Device Nodes + AI Core Links
    const devices = [];
    function addDevice(name, mesh, radius, speed, phase, tiltY, yAmp) {
      hub.add(mesh);
      const coreLine = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3()]),
        new THREE.LineBasicMaterial({ color: 0xf25f85, transparent: true, opacity: 0.2 })
      );
      hub.add(coreLine);
      const corePulse = new THREE.Mesh(
        new THREE.SphereGeometry(0.055, 12, 12),
        new THREE.MeshBasicMaterial({ color: 0xf25f85, transparent: true, opacity: 0.72 })
      );
      hub.add(corePulse);
      const rec = { name, mesh, radius, speed, phase, tiltY, yAmp, coreLine, corePulse };
      devices.push(rec);
      return rec;
    }

    // 1. Android Phone
    const phone = new THREE.Group();
    phone.add(new THREE.Mesh(new THREE.BoxGeometry(0.42, 0.82, 0.065), bodyMat(0xeb89a6)));
    const pScreen = new THREE.Mesh(new THREE.PlaneGeometry(0.35, 0.69), screenMat(0xfff3f7));
    pScreen.position.z = 0.036;
    const pDot = new THREE.Mesh(new THREE.CircleGeometry(0.035, 12), new THREE.MeshBasicMaterial({ color: 0xf25f85 }));
    pDot.position.set(0, -0.27, 0.038);
    phone.add(pScreen, pDot);
    const dPhone = addDevice('phone', phone, 2.55, 0.38, 0.15, 0.35, 0.55);

    // 2. Windows Laptop
    const laptop = new THREE.Group();
    laptop.add(new THREE.Mesh(new THREE.BoxGeometry(0.92, 0.05, 0.64), bodyMat(0xffe0e8)));
    const lid = new THREE.Mesh(new THREE.BoxGeometry(0.9, 0.56, 0.045), bodyMat(0xf49bb5));
    lid.position.set(0, 0.27, -0.29);
    lid.rotation.x = -0.2;
    const lScreen = new THREE.Mesh(new THREE.PlaneGeometry(0.78, 0.45), screenMat(0xffffff));
    lScreen.position.set(0, 0.27, -0.262);
    lScreen.rotation.x = -0.2;
    laptop.add(lid, lScreen);
    const dLaptop = addDevice('laptop', laptop, 3.15, 0.28, 2.25, -0.35, 0.6);

    // 3. Tablet / iPad
    const tablet = new THREE.Group();
    tablet.add(new THREE.Mesh(new THREE.BoxGeometry(0.78, 0.56, 0.055), bodyMat(0xf7a4bc)));
    const tScreen = new THREE.Mesh(new THREE.PlaneGeometry(0.68, 0.46), screenMat(0xfff8fa));
    tScreen.position.z = 0.031;
    const tBar = new THREE.Mesh(new THREE.PlaneGeometry(0.24, 0.025), new THREE.MeshBasicMaterial({ color: 0xf25f85, transparent: true, opacity: 0.7 }));
    tBar.position.set(0, -0.18, 0.033);
    tablet.add(tScreen, tBar);
    const dTablet = addDevice('tablet', tablet, 2.95, 0.31, 4.35, 0.55, 0.65);

    // 4. Smart Watch / Voice Node
    const watch = new THREE.Group();
    watch.add(new THREE.Mesh(new THREE.BoxGeometry(0.18, 0.62, 0.04), bodyMat(0xffc0d2)));
    const wFace = new THREE.Mesh(new THREE.CylinderGeometry(0.18, 0.18, 0.06, 20), bodyMat(0xf26b92));
    wFace.rotation.x = Math.PI * 0.5;
    const wGlass = new THREE.Mesh(new THREE.CircleGeometry(0.145, 20), screenMat(0xfff4f7));
    wGlass.position.z = 0.034;
    watch.add(wFace, wGlass);
    const dWatch = addDevice('watch', watch, 2.38, 0.46, 3.3, -0.2, 0.75);

    // 5. Browser Automation Globe Node
    const browserNode = new THREE.Group();
    browserNode.add(new THREE.Mesh(
      new THREE.SphereGeometry(0.22, 20, 20),
      new THREE.MeshPhysicalMaterial({ color: 0xffd2e0, roughness: 0.2, metalness: 0.12, transparent: true, opacity: 0.78 })
    ));
    const bRing = new THREE.Mesh(
      new THREE.TorusGeometry(0.32, 0.022, 10, 32),
      new THREE.MeshBasicMaterial({ color: 0xf25f85, transparent: true, opacity: 0.52 })
    );
    bRing.rotation.x = Math.PI * 0.4;
    browserNode.add(bRing);
    const dBrowser = addDevice('browser', browserNode, 3.4, 0.24, 5.4, -0.45, 0.5);

    // 6. Encrypted Safe Data Vault Crystal
    const vault = new THREE.Mesh(
      new THREE.OctahedronGeometry(0.27, 0),
      new THREE.MeshPhysicalMaterial({ color: 0xf47295, emissive: 0xffb3c9, emissiveIntensity: 0.18, roughness: 0.16, metalness: 0.2, clearcoat: 1.0, transparent: true, opacity: 0.72 })
    );
    const dVault = addDevice('vault', vault, 2.65, 0.34, 1.25, 0.72, 0.78);

    // ---- 2. Cross-Device Mesh Links (Phone <-> Laptop <-> Tablet <-> Watch <-> Browser <-> Vault!) ----
    const peerSpecs = [
      [dPhone, dLaptop, 0.0],
      [dLaptop, dTablet, 0.2],
      [dTablet, dPhone, 0.4],
      [dPhone, dWatch, 0.55],
      [dLaptop, dBrowser, 0.7],
      [dTablet, dVault, 0.85],
    ];
    const peerLinks = peerSpecs.map(([a, b, offset]) => {
      const line = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints([new THREE.Vector3(), new THREE.Vector3()]),
        new THREE.LineBasicMaterial({ color: 0xf47295, transparent: true, opacity: 0.26 })
      );
      hub.add(line);
      const packet = new THREE.Mesh(
        new THREE.SphereGeometry(0.06, 12, 12),
        new THREE.MeshBasicMaterial({ color: 0xe84876, transparent: true, opacity: 0.85 })
      );
      hub.add(packet);
      return { a, b, offset, line, packet };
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

      const tgt = pageTargets[state.page] || pageTargets.home;
      hub.position.x += (tgt.x - hub.position.x) * 0.04;
      hub.position.y += (tgt.y + Math.sin(t * 0.65) * 0.1 - hub.position.y) * 0.04;
      hub.position.z += (tgt.z - hub.position.z) * 0.04;
      const curS = hub.scale.x + (tgt.s - hub.scale.x) * 0.04;
      hub.scale.setScalar(curS);

      hub.rotation.y = t * 0.09 + state.mouseX * 0.28;
      hub.rotation.x = state.mouseY * 0.15;

      const breathe = 1 + Math.sin(t * 1.3) * 0.04;
      core.scale.setScalar(breathe);
      globeShell.rotation.y = t * 0.12;
      neuralShell.rotation.y = -t * 0.16;
      neuralShell.rotation.x = t * 0.08;

      orbits[0].rotation.z = t * 0.22;
      orbits[1].rotation.z = -t * 0.18;
      orbits[2].rotation.z = t * 0.13;
      orbits[3].rotation.y = Math.PI * 0.5 + t * 0.15;

      // Move orbiting devices & core links
      for (const d of devices) {
        const ang = t * d.speed + d.phase;
        const x = Math.cos(ang) * d.radius;
        const z = Math.sin(ang) * d.radius;
        const y = Math.sin(ang * 1.2 + d.tiltY) * d.yAmp;
        d.mesh.position.set(x, y, z);
        d.mesh.rotation.y = -ang + 0.3;

        const cArr = d.coreLine.geometry.attributes.position.array;
        cArr[0] = 0; cArr[1] = 0; cArr[2] = 0;
        cArr[3] = x; cArr[4] = y; cArr[5] = z;
        d.coreLine.geometry.attributes.position.needsUpdate = true;

        const travel = (Math.sin(t * 1.45 + d.phase) + 1) * 0.5;
        d.corePulse.position.set(x * travel, y * travel, z * travel);
      }

      // Update live cross-device mesh beams & traveling packets between devices!
      for (const p of peerLinks) {
        const pa = p.a.mesh.position;
        const pb = p.b.mesh.position;
        const arr = p.line.geometry.attributes.position.array;
        arr[0] = pa.x; arr[1] = pa.y; arr[2] = pa.z;
        arr[3] = pb.x; arr[4] = pb.y; arr[5] = pb.z;
        p.line.geometry.attributes.position.needsUpdate = true;

        const u = (Math.sin(t * 1.15 + p.offset * Math.PI * 2) + 1) * 0.5;
        p.packet.position.set(
          pa.x + (pb.x - pa.x) * u,
          pa.y + (pb.y - pa.y) * u,
          pa.z + (pb.z - pa.z) * u
        );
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
