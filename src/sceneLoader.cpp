#include "sceneLoader.h"
#include "json.hpp"
#include <fstream>
#include <stdexcept>

using json = nlohmann::json;

static owl::vec3f readVector3(const json& value)
{
    return { value.at("x").get<float>(), value.at("y").get<float>(), value.at("z").get<float>() };
}

SceneConfig loadScene(const std::string& path)
{
    std::ifstream f(path);
    json j = json::parse(f);

    SceneConfig scene;
    scene.computeReflections = j.value("compute_reflections", false);
    scene.useConvexHullForReflectionGathering =
        j.value("useConvexHullForReflectionGathering", false);
    if (j.contains("lightDirection"))
        scene.lightDirection = readVector3(j["lightDirection"]);

    for (auto& light : j["lights"])
    {
        bool isPunctual = light.value("type", "orthographic") == "punctual";
        float coneAngle = light.value("coneAngle", 90.0f) * M_PI / 180.0f;

        scene.lights.push_back(
            {
                readVector3(light["position"]),
                owl::vec3f(0.0f),
                light["resolutionX"], light["resolutionY"],
                isPunctual,
                false,
                coneAngle
            }
        );
    }

    if (j.contains("sphereLights"))
    {
        auto& sl = j["sphereLights"];
        scene.sphereLights.enabled = sl.value("enabled", false);
        scene.sphereLights.count = sl.value("count", 16);
        scene.sphereLights.marginFactor = sl.value("marginFactor", 2.0f);
        scene.sphereLights.coneAngleMarginDeg = sl.value("coneAngleMarginDeg", 5.0f);
    }

    if (j.contains("lineLights"))
    {
        const auto& lineLights = j["lineLights"];
        scene.lineLights.enabled = lineLights.value("enabled", false);
        if (lineLights.contains("start"))
            scene.lineLights.start = readVector3(lineLights["start"]);
        if (lineLights.contains("end"))
            scene.lineLights.end = readVector3(lineLights["end"]);
        if (scene.lineLights.enabled
            && (!lineLights.contains("start") || !lineLights.contains("end")))
            throw std::runtime_error("Enabled lineLights require start and end positions.");
        scene.lineLights.count = lineLights.value("count", 1);
        scene.lineLights.resolutionX = lineLights.value("resolutionX", 512);
        scene.lineLights.resolutionY = lineLights.value("resolutionY", 512);
        scene.lineLights.coneAngleDeg = lineLights.value("coneAngle", 45.0f);
    }

    auto implicitSurface = j.value("implicitSurface", json::object());
    auto preview = implicitSurface.value("preview", json::object());
    scene.implicitSurface = {
        implicitSurface.value("type", std::string("torus")),
        implicitSurface.value("param0", 0.75f),
        implicitSurface.value("param1", 0.5f),
        preview.value("enabled", true),
        preview.value("resolution", 128),
        preview.value("output", std::string("implicit_surface.vtp"))
    };

    for (auto& mesh : j["meshes"])
    {
        scene.meshes.push_back(
            {
                mesh["objPath"],
                mesh.value("isCausticsMesh", false),
                { mesh["position"]["x"], mesh["position"]["y"], mesh["position"]["z"] },
                { mesh["rotation"]["x"], mesh["rotation"]["y"], mesh["rotation"]["z"] },
                { mesh["scale"]["x"],    mesh["scale"]["y"],    mesh["scale"]["z"] }
            }
        );
    }

    auto& g = j["grid"];

    scene.grid = {
        { g["origin"]["x"], g["origin"]["y"], g["origin"]["z"] },
        { g["size"]["x"],   g["size"]["y"],   g["size"]["z"]},
        { g["resolution"]["x"], g["resolution"]["y"], g["resolution"]["z"] }
    };

    return scene;
}