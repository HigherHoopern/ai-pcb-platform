import React, { useCallback, useEffect, useRef, useState } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { GLTFLoader } from 'three/examples/jsm/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js';
import {
  AlertTriangle,
  Box,
  Loader2,
  Moon,
  RotateCcw,
  RotateCw,
  Sun,
} from 'lucide-react';
import { buildFileUrl } from '@/lib/apiClient';

export type CameraPreset = 'iso' | 'top' | 'bottom' | 'bottom_iso' | 'side';
type SoldermaskTheme = 'blue' | 'green' | 'black' | 'red' | 'original';

const SOLDERMASK_PALETTE: Record<
  SoldermaskTheme,
  { label: string; dot: string; hex?: number; roughness?: number; metalness?: number }
> = {
  blue: { label: '蓝板', dot: '#134ea3', hex: 0x0c3470, roughness: 0.38, metalness: 0.10 },
  green: { label: '绿板', dot: '#166534', hex: 0x0f5132, roughness: 0.38, metalness: 0.10 },
  black: { label: '黑板', dot: '#1e293b', hex: 0x161b22, roughness: 0.48, metalness: 0.08 },
  red: { label: '红板', dot: '#991b1b', hex: 0x7f1d1d, roughness: 0.38, metalness: 0.10 },
  original: { label: '原色', dot: '#a39b66' },
};

interface Interactive3dViewerProps {
  glbPath: string;
  refreshNonce?: number;
  onFallbackStatic?: () => void;
}

interface ModelMetrics {
  widthMm: number;
  depthMm: number;
  heightMm: number;
  meshes: number;
  triangles: number;
}

export const Interactive3dViewer: React.FC<Interactive3dViewerProps> = ({
  glbPath,
  refreshNonce = 0,
  onFallbackStatic,
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasHostRef = useRef<HTMLDivElement | null>(null);

  const [loading, setLoading] = useState(true);
  const [loadPct, setLoadPct] = useState(0);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [activePreset, setActivePreset] = useState<CameraPreset>('iso');
  const [autoRotate, setAutoRotate] = useState(false);
  const [lightStage, setLightStage] = useState(false);
  const [maskTheme, setMaskTheme] = useState<SoldermaskTheme>('blue');
  const [metrics, setMetrics] = useState<ModelMetrics | null>(null);
  const [reducedMotion, setReducedMotion] = useState(false);

  // Refs shared with the Three.js render loop without triggering re-init
  const sceneRef = useRef<THREE.Scene | null>(null);
  const cameraRef = useRef<THREE.PerspectiveCamera | null>(null);
  const controlsRef = useRef<OrbitControls | null>(null);
  const fitDistRef = useRef<number>(140);
  const needsRenderRef = useRef<boolean>(true);
  const pausedRef = useRef<boolean>(false);
  const autoRotateRef = useRef<boolean>(false);
  const reducedMotionRef = useRef<boolean>(false);
  const maskThemeRef = useRef<SoldermaskTheme>('blue');
  const substrateMatsRef = useRef<
    Array<{ mat: THREE.MeshStandardMaterial; origColor: THREE.Color; origRoughness: number; origMetalness: number }>
  >([]);
  const gridRef = useRef<THREE.GridHelper | null>(null);
  const animGoalRef = useRef<{
    startPos: THREE.Vector3;
    endPos: THREE.Vector3;
    startTarget: THREE.Vector3;
    endTarget: THREE.Vector3;
    startTime: number;
    durationMs: number;
  } | null>(null);

  useEffect(() => {
    const mq = window.matchMedia?.('(prefers-reduced-motion: reduce)');
    if (!mq) return;
    const apply = () => {
      reducedMotionRef.current = mq.matches;
      setReducedMotion(mq.matches);
      if (mq.matches) {
        autoRotateRef.current = false;
        setAutoRotate(false);
        if (controlsRef.current) controlsRef.current.autoRotate = false;
      }
    };
    apply();
    mq.addEventListener?.('change', apply);
    return () => mq.removeEventListener?.('change', apply);
  }, []);

  const computePresetPosition = useCallback((preset: CameraPreset, dist: number): THREE.Vector3 => {
    switch (preset) {
      case 'top':
        // 正顶视图：+X 向右，-Z (板北) 向上，微偏 Z 避开 OrbitControls 极点万向节锁
        return new THREE.Vector3(0, dist * 1.05, dist * 0.015);
      case 'bottom':
        // 正底视图：绕板 X 轴翻至底面，+X 向右，+Z 向上，使嘉立创底层丝印正立可读
        return new THREE.Vector3(0, -dist * 1.05, dist * 0.015);
      case 'bottom_iso':
        // 底面 45° 等轴测：兼顾底面器件高度与焊盘
        return new THREE.Vector3(0, -dist * 0.72, dist * 0.72);
      case 'side':
        // 正侧视图：核查母座、电感、电解电容与贴片元件高度轮廓
        return new THREE.Vector3(0, dist * 0.12, dist * 1.08);
      case 'iso':
      default:
        // 默认 45° 顶前等轴测
        return new THREE.Vector3(0, dist * 0.72, dist * 0.72);
    }
  }, []);

  const jumpToPreset = useCallback(
    (preset: CameraPreset, immediate = false) => {
      const cam = cameraRef.current;
      const ctrl = controlsRef.current;
      if (!cam || !ctrl) return;
      const endPos = computePresetPosition(preset, fitDistRef.current);
      const endTarget = new THREE.Vector3(0, 0, 0);
      setActivePreset(preset);

      if (immediate || reducedMotionRef.current) {
        animGoalRef.current = null;
        cam.position.copy(endPos);
        ctrl.target.copy(endTarget);
        ctrl.update();
        needsRenderRef.current = true;
        return;
      }

      animGoalRef.current = {
        startPos: cam.position.clone(),
        endPos,
        startTarget: ctrl.target.clone(),
        endTarget,
        startTime: performance.now(),
        durationMs: 360,
      };
      needsRenderRef.current = true;
    },
    [computePresetPosition],
  );

  // Sync stage background (dark / light) without recreating WebGL context
  useEffect(() => {
    const scene = sceneRef.current;
    if (!scene) return;
    scene.background = new THREE.Color(lightStage ? 0xe8edf5 : 0x0b1120);
    if (gridRef.current) {
      const mat = gridRef.current.material;
      const mats = Array.isArray(mat) ? mat : [mat];
      mats.forEach((m) => {
        if ('opacity' in m) {
          (m as THREE.Material & { opacity: number }).opacity = lightStage ? 0.28 : 0.16;
        }
      });
    }
    needsRenderRef.current = true;
  }, [lightStage]);

  // Sync soldermask color live on substrate meshes
  const applySoldermaskTheme = useCallback((theme: SoldermaskTheme) => {
    maskThemeRef.current = theme;
    const spec = SOLDERMASK_PALETTE[theme];
    substrateMatsRef.current.forEach(({ mat, origColor, origRoughness, origMetalness }) => {
      if (spec.hex !== undefined) {
        mat.color.setHex(spec.hex);
        mat.roughness = spec.roughness ?? 0.38;
        mat.metalness = spec.metalness ?? 0.1;
      } else {
        mat.color.copy(origColor);
        mat.roughness = origRoughness;
        mat.metalness = origMetalness;
      }
      mat.needsUpdate = true;
    });
    needsRenderRef.current = true;
  }, []);

  useEffect(() => {
    applySoldermaskTheme(maskTheme);
  }, [maskTheme, applySoldermaskTheme]);

  // Sync auto-rotate flag
  useEffect(() => {
    const next = autoRotate && !reducedMotionRef.current;
    autoRotateRef.current = next;
    if (controlsRef.current) {
      controlsRef.current.autoRotate = next;
      controlsRef.current.autoRotateSpeed = 1.6;
    }
    if (next) needsRenderRef.current = true;
  }, [autoRotate]);

  // Main WebGL / Three.js lifecycle
  useEffect(() => {
    const host = canvasHostRef.current;
    const outer = containerRef.current;
    if (!host || !outer || !glbPath) return;

    let disposed = false;
    let rafId = 0;
    let renderer: THREE.WebGLRenderer | null = null;
    let pmrem: THREE.PMREMGenerator | null = null;
    let envRT: THREE.WebGLRenderTarget | null = null;
    let controls: OrbitControls | null = null;
    let loadedRoot: THREE.Object3D | null = null;
    let resizeObserver: ResizeObserver | null = null;
    let ioFallback: IntersectionObserver | null = null;

    setLoading(true);
    setLoadPct(0);
    setErrorMsg(null);
    setMetrics(null);

    try {
      renderer = new THREE.WebGLRenderer({
        antialias: true,
        alpha: false,
        powerPreference: 'high-performance',
      });
    } catch (err) {
      setLoading(false);
      setErrorMsg(
        err instanceof Error
          ? `浏览器 WebGL 初始化失败：${err.message}`
          : '浏览器当前环境不支持 WebGL 3D 渲染',
      );
      return;
    }

    const canvas = renderer.domElement;
    canvas.setAttribute('role', 'img');
    canvas.setAttribute(
      'aria-label',
      '交互式 3D PCB 模型画布：鼠标左键拖拽可 360 度翻转查看顶面与底面，右键平移，滚轮缩放',
    );
    canvas.style.width = '100%';
    canvas.style.height = '100%';
    canvas.style.display = 'block';
    canvas.style.outline = 'none';
    host.innerHTML = '';
    host.appendChild(canvas);

    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 1.08;

    const initW = Math.max(320, host.clientWidth || 640);
    const initH = Math.max(320, host.clientHeight || 480);
    renderer.setSize(initW, initH, false);

    const scene = new THREE.Scene();
    scene.background = new THREE.Color(lightStage ? 0xe8edf5 : 0x0b1120);
    sceneRef.current = scene;

    // 离线 Studio 环境光照贴图（让镀金焊盘/锡珠/金属外壳具备真实质感）
    try {
      pmrem = new THREE.PMREMGenerator(renderer);
      const roomEnv = new RoomEnvironment();
      envRT = pmrem.fromScene(roomEnv, 0.04);
      scene.environment = envRT.texture;
      roomEnv.dispose();
    } catch {
      // fallback to directional + hemisphere lights only
    }

    // 双面均衡布光：确保旋转到底层时一样明亮通透，不会背面发黑
    const hemi = new THREE.HemisphereLight(0xf1f5ff, 0xcbd5e1, 0.85);
    scene.add(hemi);

    const topKey = new THREE.DirectionalLight(0xffffff, 1.35);
    topKey.position.set(120, 220, 140);
    scene.add(topKey);

    const topRim = new THREE.DirectionalLight(0xdbeafe, 0.55);
    topRim.position.set(-140, 110, -130);
    scene.add(topRim);

    const bottomFill = new THREE.DirectionalLight(0xf8fafc, 1.15);
    bottomFill.position.set(-100, -210, 110);
    scene.add(bottomFill);

    const bottomRim = new THREE.DirectionalLight(0xe0f2fe, 0.55);
    bottomRim.position.set(120, -130, -140);
    scene.add(bottomRim);

    const camera = new THREE.PerspectiveCamera(36, initW / initH, 0.2, 5000);
    camera.position.set(0, 100, 100);
    cameraRef.current = camera;

    controls = new OrbitControls(camera, canvas);
    controls.enableDamping = true;
    controls.dampingFactor = 0.08;
    controls.enablePan = true;
    controls.enableZoom = true;
    controls.screenSpacePanning = true;
    // 解锁完整 360° 极角范围：可以从正顶面自由翻转到正底面
    controls.minPolarAngle = 0.01;
    controls.maxPolarAngle = Math.PI - 0.01;
    controls.autoRotate = autoRotateRef.current;
    controls.autoRotateSpeed = 1.6;
    controlsRef.current = controls;

    const onControlStart = () => {
      animGoalRef.current = null;
      needsRenderRef.current = true;
    };
    const onControlChange = () => {
      needsRenderRef.current = true;
    };
    controls.addEventListener('start', onControlStart);
    controls.addEventListener('change', onControlChange);

    // WebGL 上下文丢失兜底
    const onContextLost = (ev: Event) => {
      ev.preventDefault();
      pausedRef.current = true;
      setErrorMsg('WebGL 渲染上下文已中断，请点击「重新渲染 3D」或切换到「顶/底双面图」查看。');
    };
    canvas.addEventListener('webglcontextlost', onContextLost, false);

    // ResizeObserver 自适应画布尺寸
    const handleResize = () => {
      if (!renderer || !camera || !host) return;
      const w = Math.max(240, host.clientWidth);
      const h = Math.max(240, host.clientHeight);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
      renderer.setSize(w, h, false);
      needsRenderRef.current = true;
    };
    resizeObserver = new ResizeObserver(handleResize);
    resizeObserver.observe(host);

    // 离开视口时暂停 WebGL 动画循环（优先 contentvisibilityautostatechange，兼容 IntersectionObserver）
    const onContentVisibilityChange = (ev: Event) => {
      const skipped = Boolean((ev as Event & { skipped?: boolean }).skipped);
      pausedRef.current = skipped;
      if (!skipped) needsRenderRef.current = true;
    };
    const supportsCV = 'contentVisibility' in document.documentElement.style;
    if (supportsCV) {
      outer.addEventListener('contentvisibilityautostatechange', onContentVisibilityChange);
    } else if (typeof IntersectionObserver !== 'undefined') {
      ioFallback = new IntersectionObserver(
        (entries) => {
          const visible = entries.some((e) => e.isIntersecting);
          pausedRef.current = !visible;
          if (visible) needsRenderRef.current = true;
        },
        { rootMargin: '200px' },
      );
      ioFallback.observe(outer);
    }

    // Load GLB
    const loader = new GLTFLoader();
    const url = buildFileUrl(glbPath, true);
    loader.load(
      url,
      (gltf) => {
        if (disposed) return;
        const root = gltf.scene || gltf.scenes[0];
        if (!root) {
          setLoading(false);
          setErrorMsg('3D 模型文件为空，请点击「重新渲染 3D」重新导出。');
          return;
        }

        // 统计尺寸并自动兼容 Z-up / Y-up 坐标轴（确保 PCB 始终水平放置、顶面朝 +Y）
        let box = new THREE.Box3().setFromObject(root);
        let size = new THREE.Vector3();
        box.getSize(size);
        if (size.z > 0 && size.z < size.y * 0.45 && size.z < size.x * 0.45) {
          root.rotation.x = -Math.PI / 2;
          root.updateMatrixWorld(true);
          box = new THREE.Box3().setFromObject(root);
          box.getSize(size);
        }

        const center = new THREE.Vector3();
        box.getCenter(center);
        root.position.sub(center);
        root.updateMatrixWorld(true);

        // 统计网格与三角面数量，识别 FR-4 基板材质以便支持阻焊色切换，并修复纯白丝印反光
        let meshes = 0;
        let triangles = 0;
        const foundSubstrates: Array<{
          mat: THREE.MeshStandardMaterial;
          origColor: THREE.Color;
          origRoughness: number;
          origMetalness: number;
        }> = [];
        const boardW = Math.max(size.x, 1);
        const boardD = Math.max(size.z, 1);

        root.traverse((obj) => {
          if ((obj as THREE.Mesh).isMesh) {
            const mesh = obj as THREE.Mesh;
            meshes += 1;
            const geom = mesh.geometry;
            let triCount = 0;
            if (geom) {
              triCount = geom.index
                ? Math.floor(geom.index.count / 3)
                : Math.floor((geom.attributes.position?.count || 0) / 3);
              triangles += triCount;
              geom.computeBoundingBox();
            }
            const mBox = geom?.boundingBox;
            const mSize = mBox ? mBox.getSize(new THREE.Vector3()) : null;
            const mats = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
            mats.forEach((m) => {
              if (!m) return;
              m.side = THREE.DoubleSide;
              if (m instanceof THREE.MeshStandardMaterial) {
                const c = m.color;
                // 纯白丝印降金属度避免金属发灰
                if (c.r > 0.92 && c.g > 0.92 && c.b > 0.92 && m.metalness > 0.4) {
                  m.metalness = 0.04;
                  m.roughness = 0.55;
                }
                // 识别 EasyEDA FR-4 裸基板（覆盖 >88% 板幅、厚度 <3.5mm、黄绿色 FR-4 色调且面片数最大）
                const spansBoard = Boolean(
                  mSize &&
                    mSize.x >= boardW * 0.88 &&
                    mSize.z >= boardD * 0.88 &&
                    mSize.y > 0.3 &&
                    mSize.y <= 3.8,
                );
                const isFr4Beige = c.r > 0.20 && c.g > 0.20 && c.b < c.r * 0.65 && triCount > 1000;
                if (spansBoard && isFr4Beige) {
                  foundSubstrates.push({
                    mat: m,
                    origColor: c.clone(),
                    origRoughness: m.roughness,
                    origMetalness: m.metalness,
                  });
                }
              }
            });
          }
        });
        substrateMatsRef.current = foundSubstrates;
        applySoldermaskTheme(maskThemeRef.current);

        scene.add(root);
        loadedRoot = root;

        // 淡淡的工程参考底网格（放在板子下方，避免遮挡底层元件观察）
        const maxSpan = Math.max(size.x, size.z, 30);
        const gridSize = Math.ceil((maxSpan * 2.2) / 10) * 10;
        const grid = new THREE.GridHelper(gridSize, 24, 0x3b82f6, 0x475569);
        grid.position.y = -size.y * 0.5 - Math.max(6, size.y * 0.6);
        const gridMats = Array.isArray(grid.material) ? grid.material : [grid.material];
        gridMats.forEach((m) => {
          m.transparent = true;
          m.opacity = lightStage ? 0.28 : 0.16;
          m.depthWrite = false;
        });
        scene.add(grid);
        gridRef.current = grid;

        const sphere = new THREE.Sphere();
        new THREE.Box3().setFromObject(root).getBoundingSphere(sphere);
        const radius = Math.max(sphere.radius, 12);
        const fovRad = THREE.MathUtils.degToRad(camera.fov);
        const fitDist = (radius / Math.sin(fovRad / 2)) * 0.96;
        fitDistRef.current = fitDist;

        camera.near = Math.max(0.05, radius * 0.005);
        camera.far = Math.max(2000, radius * 30);
        camera.updateProjectionMatrix();

        if (controls) {
          controls.minDistance = Math.max(4, radius * 0.32);
          controls.maxDistance = radius * 7.5;
        }

        // 动态按板子尺度调整光源距离
        const ld = radius * 3.0;
        topKey.position.set(ld * 0.8, ld * 1.5, ld * 0.9);
        topRim.position.set(-ld * 0.9, ld * 0.8, -ld * 0.9);
        bottomFill.position.set(-ld * 0.7, -ld * 1.5, ld * 0.8);
        bottomRim.position.set(ld * 0.8, -ld * 0.9, -ld * 0.9);

        setMetrics({
          widthMm: Number(size.x.toFixed(1)),
          depthMm: Number(size.z.toFixed(1)),
          heightMm: Number(size.y.toFixed(1)),
          meshes,
          triangles,
        });

        jumpToPreset('iso', true);
        setLoading(false);
        needsRenderRef.current = true;
      },
      (xhr) => {
        if (disposed) return;
        if (xhr.total > 0) {
          setLoadPct(Math.min(99, Math.round((xhr.loaded / xhr.total) * 100)));
        }
      },
      (err) => {
        if (disposed) return;
        setLoading(false);
        setErrorMsg(
          err instanceof Error
            ? `3D 模型加载失败：${err.message}`
            : '3D 模型加载失败，请点击「重新渲染 3D」重试。',
        );
      },
    );

    const tick = (now: number) => {
      if (disposed) return;
      rafId = requestAnimationFrame(tick);
      if (pausedRef.current || !renderer || !controls) return;

      let shouldDraw = needsRenderRef.current;

      // 视角平滑过渡动画
      const goal = animGoalRef.current;
      if (goal) {
        const rawT = Math.min(1, (now - goal.startTime) / goal.durationMs);
        const ease = 1 - Math.pow(1 - rawT, 3);
        camera.position.lerpVectors(goal.startPos, goal.endPos, ease);
        controls.target.lerpVectors(goal.startTarget, goal.endTarget, ease);
        shouldDraw = true;
        if (rawT >= 1) {
          animGoalRef.current = null;
        }
      }

      if (autoRotateRef.current) {
        shouldDraw = true;
      }

      if (controls.update()) {
        shouldDraw = true;
      }

      if (shouldDraw) {
        renderer.render(scene, camera);
        needsRenderRef.current = false;
      }
    };
    rafId = requestAnimationFrame(tick);

    return () => {
      disposed = true;
      cancelAnimationFrame(rafId);
      resizeObserver?.disconnect();
      ioFallback?.disconnect();
      if (supportsCV) {
        outer.removeEventListener('contentvisibilityautostatechange', onContentVisibilityChange);
      }
      canvas.removeEventListener('webglcontextlost', onContextLost);
      controls?.removeEventListener('start', onControlStart);
      controls?.removeEventListener('change', onControlChange);
      controls?.dispose();

      if (loadedRoot) {
        loadedRoot.traverse((obj) => {
          if ((obj as THREE.Mesh).isMesh) {
            const m = obj as THREE.Mesh;
            m.geometry?.dispose();
            const mats = Array.isArray(m.material) ? m.material : [m.material];
            mats.forEach((mat) => mat?.dispose());
          }
        });
      }
      gridRef.current?.geometry.dispose();
      envRT?.dispose();
      pmrem?.dispose();
      renderer?.dispose();
      sceneRef.current = null;
      cameraRef.current = null;
      controlsRef.current = null;
      gridRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [glbPath, refreshNonce]);

  const presetButtons: Array<{ id: CameraPreset; label: string }> = [
    { id: 'iso', label: '等轴测' },
    { id: 'top', label: '顶视 (Top)' },
    { id: 'bottom', label: '底视 (Bottom)' },
    { id: 'bottom_iso', label: '底斜视' },
    { id: 'side', label: '侧视高度' },
  ];

  return (
    <div
      ref={containerRef}
      style={{
        contentVisibility: 'auto',
        containIntrinsicSize: 'auto none auto 520px',
      }}
      className="relative flex-1 min-h-[480px] rounded-xl overflow-hidden border border-[var(--border-hairline)] bg-slate-950 flex flex-col"
    >
      {/* 顶部悬浮视角控制栏 */}
      <div className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 border-b border-[var(--border-hairline)] bg-[var(--surface-panel)] text-[11px] z-10">
        <div className="flex flex-wrap items-center gap-1">
          {presetButtons.map((btn) => (
            <button
              key={btn.id}
              type="button"
              onClick={() => jumpToPreset(btn.id)}
              className={`px-2.5 h-6 rounded-md border transition cursor-pointer ${
                activePreset === btn.id
                  ? 'bg-[var(--brand-primary)] text-white border-[var(--brand-primary)] font-semibold'
                  : 'border-[var(--border-hairline)] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)]'
              }`}
            >
              {btn.label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {/* 阻焊油墨颜色快捷切换 */}
          <div className="inline-flex items-center gap-1 px-1.5 h-6 rounded-md border border-[var(--border-hairline)] bg-[var(--surface-canvas)]">
            <span className="text-[10px] text-[var(--ink-muted)] mr-0.5">阻焊</span>
            {(Object.keys(SOLDERMASK_PALETTE) as SoldermaskTheme[]).map((key) => {
              const item = SOLDERMASK_PALETTE[key];
              const active = maskTheme === key;
              return (
                <button
                  key={key}
                  type="button"
                  title={`切换为${item.label}`}
                  onClick={() => setMaskTheme(key)}
                  className={`inline-flex items-center gap-1 px-1.5 h-4 rounded text-[10px] transition cursor-pointer ${
                    active
                      ? 'bg-[var(--brand-primary)]/15 text-[var(--ink-primary)] font-semibold ring-1 ring-[var(--brand-primary)]'
                      : 'text-[var(--ink-muted)] hover:text-[var(--ink-primary)]'
                  }`}
                >
                  <span
                    className="w-2 h-2 rounded-full border border-white/30 shrink-0"
                    style={{ backgroundColor: item.dot }}
                  />
                  {item.label}
                </button>
              );
            })}
          </div>

          <button
            type="button"
            disabled={reducedMotion}
            title={reducedMotion ? '系统已开启减少动态效果，自动旋转已禁用' : '切换 360° 自动缓速旋转'}
            onClick={() => setAutoRotate((v) => !v)}
            className={`inline-flex items-center gap-1 px-2 h-6 rounded-md border transition ${
              reducedMotion
                ? 'opacity-45 cursor-not-allowed border-[var(--border-hairline)] text-[var(--ink-muted)]'
                : autoRotate
                  ? 'bg-emerald-600/15 text-emerald-500 border-emerald-500/40 font-semibold cursor-pointer'
                  : 'border-[var(--border-hairline)] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer'
            }`}
          >
            <RotateCw className={`w-3 h-3 ${autoRotate ? 'animate-spin' : ''}`} aria-hidden="true" />
            自动旋转
          </button>

          <button
            type="button"
            onClick={() => setLightStage((v) => !v)}
            title="切换浅色 / 深色观察背景"
            className="inline-flex items-center gap-1 px-2 h-6 rounded-md border border-[var(--border-hairline)] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer"
          >
            {lightStage ? <Moon className="w-3 h-3" aria-hidden="true" /> : <Sun className="w-3 h-3" aria-hidden="true" />}
            {lightStage ? '深色底' : '浅色底'}
          </button>

          <button
            type="button"
            onClick={() => jumpToPreset('iso')}
            title="复位视角"
            className="inline-flex items-center gap-1 px-2 h-6 rounded-md border border-[var(--border-hairline)] text-[var(--ink-secondary)] hover:bg-[var(--surface-subtle)] cursor-pointer"
          >
            <RotateCcw className="w-3 h-3" aria-hidden="true" />
            复位
          </button>
        </div>
      </div>

      {/* Three.js WebGL 画布容器 */}
      <div className="relative flex-1 min-h-[430px] w-full">
        <div ref={canvasHostRef} className="absolute inset-0 w-full h-full cursor-grab active:cursor-grabbing" />

        {loading && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2.5 bg-slate-950/80 backdrop-blur-[2px] text-slate-200 z-20">
            <Loader2 className="w-6 h-6 animate-spin text-sky-400" aria-hidden="true" />
            <div className="text-xs font-medium">
              正在加载 3D 装配模型{loadPct > 0 ? ` (${loadPct}%)` : '...'}
            </div>
            <div className="text-[11px] text-slate-400">
              支持鼠标左键 360° 翻转查看正反面、右键平移、滚轮缩放
            </div>
          </div>
        )}

        {errorMsg && (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 bg-slate-950/92 text-slate-200 p-6 text-center z-20">
            <AlertTriangle className="w-7 h-7 text-amber-400" aria-hidden="true" />
            <div className="text-xs max-w-md leading-relaxed">{errorMsg}</div>
            {onFallbackStatic && (
              <button
                type="button"
                onClick={onFallbackStatic}
                className="px-3 py-1.5 rounded-lg bg-[var(--brand-primary)] text-white text-xs font-semibold cursor-pointer"
              >
                切换到顶/底双面静态图
              </button>
            )}
          </div>
        )}

        {/* 底部操作提示与模型尺寸 HUD */}
        {!loading && !errorMsg && (
          <div className="pointer-events-none absolute bottom-2.5 left-3 right-3 flex flex-wrap items-center justify-between gap-2 text-[10px] font-mono-code">
            <div className="px-2.5 py-1 rounded-md bg-slate-900/75 text-slate-200 border border-slate-700/60 backdrop-blur-sm">
              左键拖拽：360° 翻转正反面 · 右键：平移 · 滚轮：缩放
            </div>
            {metrics && (
              <div className="px-2.5 py-1 rounded-md bg-slate-900/75 text-sky-200 border border-slate-700/60 backdrop-blur-sm inline-flex items-center gap-1.5">
                <Box className="w-3 h-3 text-sky-400" aria-hidden="true" />
                <span>
                  {metrics.widthMm} × {metrics.depthMm} × {metrics.heightMm} mm · {(metrics.triangles / 1000).toFixed(1)}k 面 · {metrics.meshes} 材质组
                </span>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
};
