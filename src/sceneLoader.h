#pragma once
#include <vector>
#include <string>
#include <owl/common/math/vec.h>

struct LightSource
{
    owl::vec3f position;
    owl::vec3f direction;
    int resX, resY;
    bool isPunctual;
    bool hasDirection;
    float coneAngle;
};

struct LineLightConfig
{
    bool enabled = false;
    owl::vec3f start = owl::vec3f(0.0f);
    owl::vec3f end = owl::vec3f(0.0f);
    int count = 1;
    int resolutionX = 512;
    int resolutionY = 512;
    float coneAngleDeg = 45.0f;
};

struct MeshInstance
{
    std::string objPath;
    bool isCausticsMesh;
    owl::vec3f position;
    owl::vec3f rotation;
    owl::vec3f scale;
};

struct GridConfig
{
    owl::vec3f origin;
    owl::vec3f size;
    owl::vec3i cellCount;
};

struct SphereLightConfig
{
    bool enabled = false;
    int count = 16;
    float marginFactor = 2.0f;
    float coneAngleMarginDeg = 5.0f;
};

struct ImplicitSurfaceConfig
{
    std::string type;
    float param0;
    float param1;
    bool previewEnabled;
    int previewResolution;
    std::string previewOutput;
};

struct SceneConfig
{
    std::vector<LightSource> lights;
    std::vector<MeshInstance> meshes;
    GridConfig grid;
    SphereLightConfig sphereLights;
    LineLightConfig lineLights;
    owl::vec3f lightDirection = owl::vec3f(0.0f);
    ImplicitSurfaceConfig implicitSurface;
    bool computeReflections;
    bool useConvexHullForReflectionGathering;
};

SceneConfig loadScene(const std::string& path);