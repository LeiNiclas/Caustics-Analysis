#pragma once
#include <cstddef>
#include <string>
#include <owl/common/math/vec.h>
#include "implicitSurface.h"

void exportVTI(
    const std::string& filename,
    const double* grid,
    owl::vec3i dims,
    owl::vec3f origin,
    owl::vec3f cellSize,
    const std::string& fieldName
);

void exportPointsVTP(
    const std::string& filename,
    const float* xyzPoints,
    std::size_t pointCount
);

void exportLineSegmentsVTP(
    const std::string& filename,
    const float* startPoints,
    const float* endPoints,
    const int* lightIndices,
    std::size_t lineCount,
    int startPointRole,
    int endPointRole
);

void exportRayPathsVTP(
    const std::string& filename,
    const float* lightPoints,
    const float* reflectionAndMeshPoints,
    const int* lightIndices,
    std::size_t rayCount
);

void exportImplicitSurfaceVTP(
    const std::string& filename,
    ImplicitType type,
    float param0,
    float param1,
    owl::vec3f origin,
    owl::vec3f size,
    int resolution
);