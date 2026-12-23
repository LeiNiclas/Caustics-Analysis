#include "owl/owl.h"
#include "deviceCode.h"
#include "objLoader.h"
#include "sceneLoader.h"
#include "vtkExport.h"

#define STB_IMAGE_WRITE_IMPLEMENTATION
#include "stb_image_write.h"
#include <algorithm>
#include <chrono>
#include <iomanip>
#include <stdexcept>
#include <utility>
#include <vector>

extern "C" char deviceCode_ptx[];

const char *defaultSceneFileName = "scene.json";

std::vector<std::pair<std::string, double>> timingResults;

class ScopedTimer
{
public:
    explicit ScopedTimer(const std::string& stage)
        : stage_(stage), start_(Clock::now())
    {
    }

    ~ScopedTimer()
    {
        stop();
    }

    void stop()
    {
        if (stopped_)
            return;

        const double elapsedMs =
            std::chrono::duration<double, std::milli>(Clock::now() - start_).count();
        timingResults.emplace_back(stage_, elapsedMs);
        stopped_ = true;
    }

private:
    using Clock = std::chrono::steady_clock;

    std::string stage_;
    Clock::time_point start_;
    bool stopped_ = false;
};

void printTimingSummary()
{
    std::cout << "\nTiming summary:\n";
    const std::ios::fmtflags flags = std::cout.flags();
    const std::streamsize precision = std::cout.precision();
    for (const auto& timing : timingResults)
    {
        std::cout << "[timing] " << timing.first << ": "
                  << std::fixed << std::setprecision(3) << timing.second << " ms\n";
    }
    std::cout.flags(flags);
    std::cout.precision(precision);
}

const vec3f lookUp(0.0f, 1.0f, 0.0f);
const float orthoHeight = 1.0f;


struct SceneVars{
    SceneConfig config;
    std::vector<LightSource> activeLights;
};

ImplicitType getImplicitType(const std::string& type)
{
    if (type == "torus") return IMPLICIT_TORUS;
    if (type == "parabola") return IMPLICIT_PARABOLA;
    if (type == "gyroid") return IMPLICIT_GYROID;
    if (type == "perturbed_paraboloid") return IMPLICIT_PERTUBED_PARABOLOID;
    if (type == "cushion_surface") return IMPLICIT_CUSHION_SURFACE;
    if (type == "tanglecube") return IMPLICIT_TANGLECUBE;
    if (type == "hyperbolic_paraboloid") return IMPLICIT_HYPERBOLIC_PARABOLOID;
    if (type == "elongated_torus") return IMPLICIT_TORUS_ELONGATED;

    throw std::runtime_error(
        "Unsupported implicitSurface.type '" + type
        + "'. Expected torus, parabola, gyroid, perturbed_paraboloid, "
          "cushion_surface, tanglecube, or hyperbolic_paraboloid.");
}


// ---- CAMERA ----
void setupCameraFromLight(OWLRayGen rayGen, OWLBuffer frameBuffer, OWLGroup world, const LightSource& light, const vec2i& fbSize)
{
    vec3f pos = light.position;
    vec3f target = vec3f(0.0f, 0.0f, 0.0f);
    vec3f fwd = light.hasDirection ? normalize(light.direction) : normalize(target - pos);
    float aspect = fbSize.x / float(fbSize.y);
    
    vec3f right(0.0f), up(0.0f), origin;

    if (light.isPunctual)
    {
        origin = pos;
    }
    else
    {
        right = orthoHeight * aspect * normalize(cross(fwd, lookUp));
        up = orthoHeight * normalize(cross(right, fwd));
        origin = pos - 0.5f * right - 0.5f * up;
    }

    owlRayGenSetBuffer(rayGen, "fbPtr", frameBuffer);
    owlRayGenSet2i(rayGen, "fbSize", (const owl2i&)fbSize);
    owlRayGenSetGroup(rayGen, "world", world);
    owlRayGenSet3f(rayGen, "camera.pos", (const owl3f&)origin);
    owlRayGenSet3f(rayGen, "camera.dir_00", (const owl3f&)fwd);
    owlRayGenSet3f(rayGen, "camera.dir_du", (const owl3f&)right);
    owlRayGenSet3f(rayGen, "camera.dir_dv", (const owl3f&)up);
    owlRayGenSet1i(rayGen, "isPunctual", light.isPunctual ? 1 : 0);
    owlRayGenSet1f(rayGen, "coneAngle", light.coneAngle);
}

std::vector<LightSource> generateLineLights(const LineLightConfig& config)
{
    if (config.count <= 0)
        throw std::runtime_error("lineLights.count must be positive.");
    if (config.resolutionX <= 0 || config.resolutionY <= 0)
        throw std::runtime_error("Line light resolutions must be positive.");
    if (!(config.coneAngleDeg > 0.0f && config.coneAngleDeg < 180.0f))
        throw std::runtime_error("lineLights.coneAngle must be between 0 and 180 degrees.");

    std::vector<LightSource> lights;
    lights.reserve(static_cast<std::size_t>(config.count));

    for (int i = 0; i < config.count; ++i)
    {
        const float t = config.count == 1
            ? 0.5f
            : static_cast<float>(i) / static_cast<float>(config.count - 1);
        const vec3f position = config.start + t * (config.end - config.start);
        lights.push_back({
            position,
            vec3f(0.0f),
            config.resolutionX,
            config.resolutionY,
            true,
            false,
            config.coneAngleDeg * static_cast<float>(M_PI / 180.0)
        });
    }
    return lights;
}


std::vector<LightSource> generateSphereLights(int count, vec3f gridCenter, float boundingRadius,float marginFactor, float coneAngleMarginDeg)
{
    std::vector<LightSource> lights;
    lights.reserve(count);

    const float radius = marginFactor * boundingRadius;
    const float coneAngle = asinf(std::min(1.0f, boundingRadius / radius)) + coneAngleMarginDeg * (M_PI / 180.0f);
    const float goldenAngle = M_PI * (3.0f - sqrtf(5.0f));

    for (int i = 0; i < count; ++i)
    {
        float y = (count > 1) ? 1.0f - (i / float(count - 1)) * 2.0f : 0.0f;
        float r = sqrtf(std::max(0.0f, 1.0f - y * y));
        float theta = goldenAngle * i;

        vec3f pos = gridCenter + radius * vec3f(cosf(theta) * r, y, sinf(theta) * r);

        lights.push_back({pos, vec3f(0.0f), 100, 100, true, false, coneAngle});
    }

    return lights;
}

SceneVars createScene(const SceneConfig& scene){
    std::vector<LightSource> activeLights;

    if (scene.lineLights.enabled && scene.sphereLights.enabled)
        throw std::runtime_error("Enable only one light mode: lineLights or sphereLights.");

    if (scene.lineLights.enabled)
    {
        activeLights = generateLineLights(scene.lineLights);
    }
    else if (scene.sphereLights.enabled)
    {
        const vec3f gridCenter = scene.grid.origin + 0.5f * scene.grid.size;
        const float boundingRadius = 0.5f * length(scene.grid.size);

        activeLights = generateSphereLights(
            scene.sphereLights.count, gridCenter, boundingRadius,
            scene.sphereLights.marginFactor, scene.sphereLights.coneAngleMarginDeg
        );
    }
    else
    {
        activeLights = scene.lights;
    }

    if (!scene.sphereLights.enabled)
    {
        const bool hasConfiguredDirection =
            dot(scene.lightDirection, scene.lightDirection) > 0.0f;
        for (LightSource& light : activeLights)
        {
            light.direction = scene.lightDirection;
            light.hasDirection = hasConfiguredDirection;
            if (!hasConfiguredDirection && dot(light.position, light.position) <= 0.0f)
                throw std::runtime_error(
                    "A light at the origin requires a non-zero lightDirection.");
        }
    }

    SceneVars sceneVars = SceneVars();
    sceneVars.config = scene;

    if (activeLights.empty())
    {
        std::cerr << "No light sources in scene.json." << std::endl;
        return sceneVars;
    }

    sceneVars.activeLights = std::vector<LightSource>(activeLights);

    return sceneVars;
}



int main(int ac, char **av){
    ScopedTimer totalTimer("Total runtime");
    std::string sceneFilePath = (ac > 1) ? av[1] : defaultSceneFileName;
    ScopedTimer sceneLoadTimer("Scene configuration loading");
    const SceneConfig config = loadScene(sceneFilePath);
    sceneLoadTimer.stop();
    const ImplicitType implicitType = getImplicitType(config.implicitSurface.type);
    const bool previewOnly = ac > 2 && std::string(av[2]) == "--preview-only";

    if (previewOnly)
    {
        if (!config.implicitSurface.previewEnabled)
        {
            std::cout << "Implicit surface preview is disabled in the scene config.\n";
            totalTimer.stop();
            printTimingSummary();
            return 0;
        }

        ScopedTimer previewTimer("Implicit-surface preview generation and export");
        exportImplicitSurfaceVTP(
            config.implicitSurface.previewOutput,
            implicitType,
            config.implicitSurface.param0,
            config.implicitSurface.param1,
            config.grid.origin,
            config.grid.size,
            config.implicitSurface.previewResolution);
        std::cout << "Wrote implicit surface preview to "
                  << config.implicitSurface.previewOutput << '\n';
        previewTimer.stop();
        totalTimer.stop();
        printTimingSummary();
        return 0;
    }

    ScopedTimer scenePreparationTimer("Scene and ray-tracing setup");
    SceneVars scene = createScene(config);
    vec2i fbSize(0);
    for (const LightSource& light : scene.activeLights)
    {
        if (light.resX <= 0 || light.resY <= 0)
            throw std::runtime_error("Light resolutions must be positive.");
        fbSize.x = std::max(fbSize.x, light.resX);
        fbSize.y = std::max(fbSize.y, light.resY);
    }

    // Initialize CUDA and Optix
    OWLContext context = owlContextCreate(nullptr, 1);

    OWLVarDecl implicitGeomVars[] = {
        { "type", OWL_INT, OWL_OFFSETOF(ImplicitGeomData, type) },
        { "param0", OWL_FLOAT, OWL_OFFSETOF(ImplicitGeomData, param0) },
        { "param1", OWL_FLOAT, OWL_OFFSETOF(ImplicitGeomData, param1) },
        { "world", OWL_GROUP, OWL_OFFSETOF(ImplicitGeomData, world) }
    };

    OWLGeomType implicitGeomType = owlGeomTypeCreate(
        context,
        OWL_GEOM_USER,
        sizeof(implicitGeomVars),
        implicitGeomVars,
        4
    );

    OWLVarDecl trianglesGeomVars[] = {
        { "index", OWL_BUFPTR, OWL_OFFSETOF(TrianglesGeomData, index) },
        { "vertex", OWL_BUFPTR, OWL_OFFSETOF(TrianglesGeomData, vertex) },
        { "world", OWL_GROUP, OWL_OFFSETOF(TrianglesGeomData, world)}
    };

    OWLGeomType trianglesGeomType = owlGeomTypeCreate(
        context,                    // Context
        OWL_TRIANGLES,              // Geometry type
        sizeof(TrianglesGeomData),  // Size
        trianglesGeomVars,          // Variables
        3                           // # of variables
    );


    // PTX = converted CUDA code
    OWLModule module = owlModuleCreate(context, deviceCode_ptx);

    //declare programs
    owlGeomTypeSetIntersectProg(implicitGeomType, 0, module, "Implicit");
    owlGeomTypeSetClosestHit(implicitGeomType, 0, module, "Implicit");
    owlGeomTypeSetBoundsProg(implicitGeomType, module, "Implicit");
    owlGeomTypeSetClosestHit(trianglesGeomType, 0, module, "TriangleMesh");

    // -------- DEFINE IMPLICIT SURFACE --------
    OWLGeom implicitGeom = owlGeomCreate(context, implicitGeomType);
    owlGeomSet1i(implicitGeom, "type", implicitType);
    owlGeomSet1f(implicitGeom, "param0", scene.config.implicitSurface.param0);
    owlGeomSet1f(implicitGeom, "param1", scene.config.implicitSurface.param1);
    owlGeomSetPrimCount(implicitGeom, 1);


    const MeshInstance* causticsMeshConfig = nullptr;
    if (scene.config.computeReflections)
    {
        for (const MeshInstance& mesh : scene.config.meshes)
        {
            if (!mesh.isCausticsMesh)
                continue;
            if (causticsMeshConfig)
                throw std::runtime_error("scene.json must mark at most one mesh as isCausticsMesh.");
            causticsMeshConfig = &mesh;
        }
    }

    TriangleMesh causticsMesh;
    TriangleMesh reflectionQueryMesh;
    if (causticsMeshConfig)
    {
        causticsMesh = loadObj(causticsMeshConfig->objPath);
        if (causticsMesh.vertices.empty() || causticsMesh.indices.empty())
            throw std::runtime_error("The mesh marked isCausticsMesh has no triangles.");
        if (scene.config.useConvexHullForReflectionGathering)
        {
            causticsMesh = convexHull(causticsMesh);
            saveObj(causticsMesh, causticsMeshConfig->objPath);
            std::cout << "Saved convex hull over the combined caustics mesh at "
                      << causticsMeshConfig->objPath << " ("
                      << causticsMesh.vertices.size() << " vertices, "
                      << causticsMesh.indices.size() << " triangles)\n";
        }
        else
            std::cout << "Loaded caustics ridge mesh " << causticsMeshConfig->objPath
                      << " (" << causticsMesh.vertices.size() << " vertices, "
                      << causticsMesh.indices.size() << " triangles)\n";

        applyTransform(causticsMesh, causticsMeshConfig->position,
                       causticsMeshConfig->rotation, causticsMeshConfig->scale);
        reflectionQueryMesh = causticsMesh;
    }

    // Set grid params
    const vec3i gridDims = scene.config.grid.cellCount;
    const vec3f gridOrigin = scene.config.grid.origin;
    const vec3f gridCellSize = scene.config.grid.size / vec3f((float)gridDims.x, (float)gridDims.y, (float)gridDims.z);
    const int totalCells = gridDims.x * gridDims.y * gridDims.z;

    std::cout << "Grid: " << gridDims.x << "x" << gridDims.y << "x" << gridDims.z
              << " CellSize: " << gridCellSize.x << std::endl;

    // -------- BUFFER SETUP --------
    // ---- Reflection capture buffers ----
    const uint32_t reflectionCapacity = static_cast<uint32_t>(
        fbSize.x * fbSize.y * scene.activeLights.size());
    const int reflectionBufferSize = 6 * static_cast<int>(reflectionCapacity);
    std::vector<float> zerosReflection(reflectionBufferSize, 0.f);
    OWLBuffer reflectionPoints = owlDeviceBufferCreate(
        context, OWL_FLOAT, reflectionBufferSize, zerosReflection.data());
    std::vector<int> zerosLightIndices(reflectionCapacity, 0);
    OWLBuffer reflectionLightIndices = owlDeviceBufferCreate(
        context, OWL_INT, reflectionCapacity, zerosLightIndices.data());
    const int zeroCounter = 0;
    OWLBuffer counterBuffer = owlDeviceBufferCreate(context, OWL_INT, 1, &zeroCounter);

    // ---- Grid-Buffer ----
    std::vector<double> zeros(totalCells, 0.f);

    OWLBuffer primaryGridBuffer = owlDeviceBufferCreate(context, OWL_USER_TYPE(double), totalCells, zeros.data());
    OWLBuffer bounceGridBuffer = owlDeviceBufferCreate(context, OWL_USER_TYPE(double), totalCells, zeros.data());

    // -------- RAY GENERATION SHADER SETUP --------
    // ---- Miss Program ----
    OWLVarDecl missProgVars[] = {
        { "color0", OWL_FLOAT3, OWL_OFFSETOF(MissProgData, color0) },
        { "color1", OWL_FLOAT3, OWL_OFFSETOF(MissProgData, color1) },
        { /* Sentinel */ }
    };

    OWLMissProg missProg = owlMissProgCreate(
        context,
        module,
        "miss",
        sizeof(MissProgData),
        missProgVars,
        -1
    );

    owlMissProgSet3f(missProg, "color0", owl3f{0.8f, 0.0f, 0.0f});
    owlMissProgSet3f(missProg, "color1", owl3f{0.8f, 0.8f, 0.8f});

    // ---- Ray Generation ----
    OWLVarDecl rayGenVars[] =
    {
        { "fbPtr",          OWL_BUFPTR, OWL_OFFSETOF(RayGenData, fbPtr)},
        { "fbSize",         OWL_INT2,   OWL_OFFSETOF(RayGenData, fbSize)},
        { "world",          OWL_GROUP,  OWL_OFFSETOF(RayGenData, world)},
        { "camera.pos",     OWL_FLOAT3, OWL_OFFSETOF(RayGenData, camera.pos)},
        { "camera.dir_00",  OWL_FLOAT3, OWL_OFFSETOF(RayGenData, camera.dir_00)},
        { "camera.dir_du",  OWL_FLOAT3, OWL_OFFSETOF(RayGenData, camera.dir_du)},
        { "camera.dir_dv",  OWL_FLOAT3, OWL_OFFSETOF(RayGenData, camera.dir_dv)},
        { "primaryGrid",    OWL_BUFPTR, OWL_OFFSETOF(RayGenData, primaryGrid)},
        { "bounceGrid",     OWL_BUFPTR, OWL_OFFSETOF(RayGenData, bounceGrid)},
        { "gridOrigin",     OWL_FLOAT3, OWL_OFFSETOF(RayGenData, gridOrigin)},
        { "gridCellSize",   OWL_FLOAT3, OWL_OFFSETOF(RayGenData, gridCellSize)},
        { "gridDims",       OWL_INT3,   OWL_OFFSETOF(RayGenData, gridDims)},
        { "isPunctual",     OWL_INT,    OWL_OFFSETOF(RayGenData, isPunctual)},
        { "coneAngle",      OWL_FLOAT,  OWL_OFFSETOF(RayGenData, camera.coneAngle)},
        { "reflectionPoints", OWL_BUFPTR, OWL_OFFSETOF(RayGenData, reflectionPoints)},
        { "reflectionLightIndices", OWL_BUFPTR, OWL_OFFSETOF(RayGenData, reflectionLightIndices)},
        { "reflectionCounter", OWL_BUFPTR, OWL_OFFSETOF(RayGenData, reflectionCounter)},
        { "reflectionCapacity", OWL_INT, OWL_OFFSETOF(RayGenData, reflectionCapacity)},
        { "lightIndex", OWL_INT, OWL_OFFSETOF(RayGenData, lightIndex)},
        { /* sentinel to mark end of list */ }
    };

    OWLRayGen rayGen = owlRayGenCreate(
        context,            // Context
        module,             // Module
        "rayGen",           // Name
        sizeof(RayGenData), // Size
        rayGenVars,         // Variables
        -1                  // ???
    );

    OWLBuffer frameBuffer = owlHostPinnedBufferCreate(context, OWL_INT, fbSize.x * fbSize.y);

    // Set grid data into the raygen once (shared across lights)
    owlRayGenSetBuffer(rayGen, "primaryGrid", primaryGridBuffer);
    owlRayGenSetBuffer(rayGen, "bounceGrid", bounceGridBuffer);
    owlRayGenSetBuffer(rayGen, "reflectionPoints", reflectionPoints);
    owlRayGenSetBuffer(rayGen, "reflectionLightIndices", reflectionLightIndices);
    owlRayGenSetBuffer(rayGen, "reflectionCounter", counterBuffer);
    owlRayGenSet1i(rayGen, "reflectionCapacity", static_cast<int>(reflectionCapacity));
    owlRayGenSet3f(rayGen, "gridOrigin", (const owl3f&)gridOrigin);
    owlRayGenSet3f(rayGen, "gridCellSize", (const owl3f&)gridCellSize);
    owlRayGenSet3i(rayGen, "gridDims", (const owl3i&)gridDims);

    owlBuildPrograms(context);
    owlBuildPipeline(context);

    OWLGroup implicitGroup = owlUserGeomGroupCreate(context, 1, &implicitGeom);
    owlGroupBuildAccel(implicitGroup);

    OWLGroup world = owlInstanceGroupCreate(context, 1, &implicitGroup);
    owlGroupBuildAccel(world);

    // Primary rays only see the implicit surface. Secondary rays additionally
    // see the imported ridge mesh, so it cannot block the incoming rays.
    owlGeomSetGroup(implicitGeom, "world", world);
    if (causticsMeshConfig)
    {
        OWLBuffer vertexBuffer = owlDeviceBufferCreate(
            context, OWL_FLOAT3, reflectionQueryMesh.vertices.size(), reflectionQueryMesh.vertices.data());
        OWLBuffer indexBuffer = owlDeviceBufferCreate(
            context, OWL_INT3, reflectionQueryMesh.indices.size(), reflectionQueryMesh.indices.data());

        OWLGeom causticsGeom = owlGeomCreate(context, trianglesGeomType);
        owlTrianglesSetVertices(causticsGeom, vertexBuffer,
                               reflectionQueryMesh.vertices.size(), sizeof(vec3f), 0);
        owlTrianglesSetIndices(causticsGeom, indexBuffer,
                              reflectionQueryMesh.indices.size(), sizeof(vec3i), 0);
        owlGeomSetBuffer(causticsGeom, "vertex", vertexBuffer);
        owlGeomSetBuffer(causticsGeom, "index", indexBuffer);

        OWLGroup causticsGeomGroup = owlTrianglesGeomGroupCreate(context, 1, &causticsGeom);
        owlGroupBuildAccel(causticsGeomGroup);
        OWLGroup queryGroups[] = { implicitGroup, causticsGeomGroup };
        OWLGroup secondaryWorld = owlInstanceGroupCreate(context, 2, queryGroups);
        owlGroupBuildAccel(secondaryWorld);
        owlGeomSetGroup(implicitGeom, "world", secondaryWorld);
        owlGeomSetGroup(causticsGeom, "world", secondaryWorld);
    }
    scenePreparationTimer.stop();

    // -------- RENDER FOR EACH LIGHT SOURCE --------
    ScopedTimer renderTimer("Ray tracing across all lights");
    for (int i = 0; i < scene.activeLights.size(); ++i)
    {
        const LightSource& light = scene.activeLights[i];

        std::cout << "Rendering Light " << i
                  << " at (" << light.position.x << ", " << light.position.y << ", " << light.position.z << ")";
        
        const vec2i lightFbSize(light.resX, light.resY);
        setupCameraFromLight(rayGen, frameBuffer, world, light, lightFbSize);
        owlRayGenSet1i(rayGen, "lightIndex", i);
        owlBuildSBT(context);
        owlRayGenLaunch2D(rayGen, lightFbSize.x, lightFbSize.y);
    }
    cudaDeviceSynchronize();
    renderTimer.stop();
    std::cout << "Done\n";

    // -------- READ GRID + EXPORT VTK --------
    // primaryGridBuffer/bounceGridBuffer are device buffers; read back to host
    ScopedTimer readbackTimer("GPU-to-host readback");
    std::vector<double> hostPrimary(totalCells);
    std::vector<double> hostBounce(totalCells);
    std::vector<float>  hostReflections(reflectionBufferSize);
    std::vector<int> hostReflectionLightIndices(reflectionCapacity);
    int hostReflectionCount = 0;

    cudaMemcpy(hostPrimary.data(), owlBufferGetPointer(primaryGridBuffer, 0),
               totalCells * sizeof(double), cudaMemcpyDeviceToHost);
    cudaMemcpy(hostBounce.data(), owlBufferGetPointer(bounceGridBuffer, 0),
               totalCells * sizeof(double), cudaMemcpyDeviceToHost);
    cudaMemcpy(hostReflections.data(), owlBufferGetPointer(reflectionPoints, 0),
               reflectionBufferSize * sizeof(float), cudaMemcpyDeviceToHost);
    cudaMemcpy(hostReflectionLightIndices.data(), owlBufferGetPointer(reflectionLightIndices, 0),
               reflectionCapacity * sizeof(int), cudaMemcpyDeviceToHost);
    cudaMemcpy(&hostReflectionCount, owlBufferGetPointer(counterBuffer, 0),
               sizeof(int), cudaMemcpyDeviceToHost);
    readbackTimer.stop();

    const std::size_t exportedReflectionCount = static_cast<std::size_t>(
        std::max(0, std::min(hostReflectionCount, static_cast<int>(reflectionCapacity))));
    
    const double invN = 1.0 / (double)scene.activeLights.size();
    //for (auto& v : hostPrimary) v *= invN;
    //for (auto& v : hostBounce)  v *= invN;

    ScopedTimer exportTimer("VTK export");
    exportVTI("caustics_primary.vtu", hostPrimary.data(), gridDims, gridOrigin, gridCellSize, "primary");
    exportVTI("caustics_bounce.vtu", hostBounce.data(), gridDims, gridOrigin, gridCellSize, "bounce");
    
    if (causticsMeshConfig)
    {
        std::vector<float> hostLightPositions(3 * exportedReflectionCount);
        std::vector<float> hostReflectionPoints(3 * exportedReflectionCount);
        std::vector<float> hostMeshHitPoints(3 * exportedReflectionCount);
        for (std::size_t i = 0; i < exportedReflectionCount; ++i)
        {
            const std::size_t source = 6 * i;
            const std::size_t destination = 3 * i;
            const LightSource& light = scene.activeLights[hostReflectionLightIndices[i]];
            hostLightPositions[destination] = light.position.x;
            hostLightPositions[destination + 1] = light.position.y;
            hostLightPositions[destination + 2] = light.position.z;
            hostReflectionPoints[destination] = hostReflections[source];
            hostReflectionPoints[destination + 1] = hostReflections[source + 1];
            hostReflectionPoints[destination + 2] = hostReflections[source + 2];
            hostMeshHitPoints[destination] = hostReflections[source + 3];
            hostMeshHitPoints[destination + 1] = hostReflections[source + 4];
            hostMeshHitPoints[destination + 2] = hostReflections[source + 5];
        }
        exportPointsVTP("caustic_reflection_points.vtp", hostReflectionPoints.data(), exportedReflectionCount);
        exportRayPathsVTP(
            "caustic_ray_paths.vtp",
            hostLightPositions.data(),
            hostReflections.data(),
            hostReflectionLightIndices.data(),
            exportedReflectionCount);
        exportLineSegmentsVTP(
            "caustic_light_to_reflection_paths.vtp",
            hostLightPositions.data(),
            hostReflectionPoints.data(),
            hostReflectionLightIndices.data(),
            exportedReflectionCount,
            0,
            1);
        exportLineSegmentsVTP(
            "caustic_reflection_paths.vtp",
            hostReflectionPoints.data(),
            hostMeshHitPoints.data(),
            hostReflectionLightIndices.data(),
            exportedReflectionCount,
            1,
            2);

        std::cout << "Reflected rays hitting the caustics mesh: "
                  << exportedReflectionCount << std::endl;
        if (hostReflectionCount > static_cast<int>(reflectionCapacity))
            std::cerr << "Warning: reflection-point capture reached its capacity; some points were not exported.\n";
    }
    else
    {
        std::cout << "No caustics mesh marked as isCausticsMesh; reflection points were not exported.\n";
    }
    exportTimer.stop();

    // -------- CLEAN UP --------
    ScopedTimer cleanupTimer("Resource cleanup");
    owlBufferRelease(frameBuffer);
    owlBufferRelease(reflectionLightIndices);
    owlBufferRelease(reflectionPoints);
    owlBufferRelease(counterBuffer);
    // for (auto& vb : vertexBuffers) owlBufferRelease(vb);
    // for (auto& ib : indexBuffers) owlBufferRelease(ib);
    owlRayGenRelease(rayGen);
    owlModuleRelease(module);
    owlContextDestroy(context);
    cleanupTimer.stop();

    totalTimer.stop();
    printTimingSummary();
    return 0;
}